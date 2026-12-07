/**
 * Tests for the provider-output → `EmbeddingResult[]` normalizer.
 *
 * This module is written **tolerantly on purpose**: it accepts several key
 * spellings for the same concept, so a provider changing `startSec` to `startMs`
 * degrades into "still works" rather than "silently stores whole-asset vectors
 * where clips were expected". These tests pin that tolerance, and — more
 * importantly — pin the one thing it must NEVER do: emit an empty vector. A
 * silently-empty vector stores successfully, matches nothing, and looks like a
 * relevance bug months later.
 */

import { describe, it, expect } from 'vitest';
import {
    EmbeddingShapeError,
    embedUsage,
    fromDenseVectors,
    normalizeBatch,
    normalizeItemEmbeddings,
    resolveDimension,
} from '../../domain/embed-normalizer.js';
import type { EmbedItem, EmbeddingResult } from '../../domain/models.js';

const item = (id = 'a-1'): EmbedItem => ({ id, modality: 'video', content: {} });

describe('normalizeItemEmbeddings — vector location', () => {
    it.each([
        ['embedding', { embedding: [0.1, 0.2] }],
        ['vector', { vector: [0.1, 0.2] }],
        ['float', { float: [0.1, 0.2] }],
        ['values', { values: [0.1, 0.2] }],
        ['data', { data: [0.1, 0.2] }],
    ])('finds the float array under %s', (_key, payload) => {
        const [result] = normalizeItemEmbeddings(item(), payload);
        expect(result!.vector).toEqual([0.1, 0.2]);
        expect(result!.metadata.dim).toBe(2);
    });

    it('accepts a bare float array', () => {
        const [result] = normalizeItemEmbeddings(item(), [0.1, 0.2, 0.3]);
        expect(result!.vector).toEqual([0.1, 0.2, 0.3]);
    });

    it.each([
        ['data', { data: [{ embedding: [0.1] }, { embedding: [0.2] }] }],
        ['embeddings', { embeddings: [{ embedding: [0.1] }, { embedding: [0.2] }] }],
        ['results', { results: [{ embedding: [0.1] }, { embedding: [0.2] }] }],
        ['outputs', { outputs: [{ embedding: [0.1] }, { embedding: [0.2] }] }],
    ])('flattens a collection under %s', (_key, payload) => {
        expect(normalizeItemEmbeddings(item(), payload)).toHaveLength(2);
    });

    it('descends one nesting level', () => {
        const payload = { data: { embeddings: [{ embedding: [0.1] }] } };
        expect(normalizeItemEmbeddings(item(), payload)).toHaveLength(1);
    });

    it('stamps the item id on every result', () => {
        const payload = { embeddings: [{ embedding: [0.1] }, { embedding: [0.2] }] };
        const results = normalizeItemEmbeddings(item('asset-9'), payload);
        expect(results.map((r) => r.id)).toEqual(['asset-9', 'asset-9']);
    });
});

describe('normalizeItemEmbeddings — clip scope', () => {
    it.each([
        ['startMs/endMs', { embedding: [0.1], startMs: 0, endMs: 6000 }, 0, 6000],
        ['start_ms/end_ms', { embedding: [0.1], start_ms: 0, end_ms: 6000 }, 0, 6000],
        ['startSec/endSec', { embedding: [0.1], startSec: 0, endSec: 6 }, 0, 6000],
        ['start_sec/end_sec', { embedding: [0.1], start_sec: 1.5, end_sec: 7.5 }, 1500, 7500],
        ['start/end', { embedding: [0.1], start: 6, end: 12 }, 6000, 12000],
    ])('reads %s and normalizes to milliseconds', (_label, entry, startMs, endMs) => {
        const [result] = normalizeItemEmbeddings(item(), entry);
        expect(result!.metadata.scope).toBe('clip');
        expect(result!.metadata.startMs).toBe(startMs);
        expect(result!.metadata.endMs).toBe(endMs);
    });

    it('treats a bounded range as a clip and an unbounded one as whole', () => {
        const clip = normalizeItemEmbeddings(item(), { embedding: [0.1], startMs: 0, endMs: 1 });
        expect(clip[0]!.metadata.scope).toBe('clip');

        // Half a range cannot be stored as a searchable timecode, and guessing the
        // missing bound from a neighbouring entry would invent data.
        const partial = normalizeItemEmbeddings(item(), { embedding: [0.1], startMs: 0 });
        expect(partial[0]!.metadata.scope).toBe('whole');
        expect(partial[0]!.metadata.startMs).toBeUndefined();
    });

    it('keeps clips in provider order, which for a clip model is chronological', () => {
        const payload = {
            embeddings: [
                { embedding: [0.1], startMs: 0, endMs: 6000 },
                { embedding: [0.2], startMs: 6000, endMs: 12000 },
                { embedding: [0.3], startMs: 12000, endMs: 18000 },
            ],
        };
        const results = normalizeItemEmbeddings(item(), payload);
        expect(results.map((r) => r.metadata.startMs)).toEqual([0, 6000, 12000]);
    });

    it('records the provider embedding option when present', () => {
        const [visual] = normalizeItemEmbeddings(item(), {
            embedding: [0.1],
            embeddingOption: 'visual-text',
        });
        expect(visual!.metadata.embeddingOption).toBe('visual-text');

        const [audio] = normalizeItemEmbeddings(item(), {
            embedding: [0.1],
            embedding_option: 'audio',
        });
        expect(audio!.metadata.embeddingOption).toBe('audio');
    });
});

describe('normalizeItemEmbeddings — refusal to invent', () => {
    it('throws rather than emitting an empty vector', () => {
        // The load-bearing test. An empty vector stores successfully, matches
        // nothing, and is indistinguishable from a relevance problem later.
        expect(() => normalizeItemEmbeddings(item(), {})).toThrow(EmbeddingShapeError);
    });

    it('names the item and carries the shape it saw', () => {
        try {
            normalizeItemEmbeddings(item('asset-7'), { unexpected: 'shape' });
            expect.unreachable();
        } catch (error) {
            expect((error as Error).message).toContain("'asset-7'");
            expect((error as EmbeddingShapeError).observed).toEqual({ unexpected: 'shape' });
        }
    });

    it('rejects an entry in a collection that has no float array', () => {
        const payload = { embeddings: [{ embedding: [0.1] }, { note: 'no vector here' }] };
        expect(() => normalizeItemEmbeddings(item(), payload)).toThrow(EmbeddingShapeError);
    });

    it('rejects a non-numeric array', () => {
        expect(() => normalizeItemEmbeddings(item(), { embedding: ['a', 'b'] })).toThrow(
            EmbeddingShapeError,
        );
    });

    it('rejects an empty array', () => {
        expect(() => normalizeItemEmbeddings(item(), { embedding: [] })).toThrow(
            EmbeddingShapeError,
        );
    });
});

describe('normalizeBatch', () => {
    it('groups results by item in request order', () => {
        const items = [item('a'), item('b')];
        const payloads = [
            { embeddings: [{ embedding: [0.1], startMs: 0, endMs: 1 }] },
            {
                embeddings: [
                    { embedding: [0.2], startMs: 0, endMs: 1 },
                    { embedding: [0.3], startMs: 1, endMs: 2 },
                ],
            },
        ];
        const results = normalizeBatch(items, payloads);
        // 'a' contributes one entry, 'b' contributes two consecutive entries —
        // the documented relaxation of one-result-per-item for clip models.
        expect(results.map((r) => r.id)).toEqual(['a', 'b', 'b']);
    });

    it('rejects a payload/item count mismatch', () => {
        expect(() => normalizeBatch([item('a'), item('b')], [{ embedding: [0.1] }])).toThrow(
            EmbeddingShapeError,
        );
    });
});

describe('fromDenseVectors', () => {
    it('pairs each vector with its item by position', () => {
        const items = [item('a'), item('b')];
        const results = fromDenseVectors(items, [[0.1], [0.2]]);
        expect(results.map((r) => r.id)).toEqual(['a', 'b']);
        expect(results.map((r) => r.vector)).toEqual([[0.1], [0.2]]);
        expect(results.every((r) => r.metadata.scope === 'whole')).toBe(true);
    });

    it('copies the vector rather than aliasing the SDK array', () => {
        const source = [0.1, 0.2];
        const [result] = fromDenseVectors([item('a')], [source]);
        source[0] = 9;
        expect(result!.vector).toEqual([0.1, 0.2]);
    });

    it('names the position when a vector is missing', () => {
        // The SDK guarantees one vector per input, so a gap here is a real error,
        // not an unfamiliar shape.
        try {
            fromDenseVectors([item('a'), item('b')], [[0.1]]);
            expect.unreachable();
        } catch (error) {
            expect((error as Error).message).toContain('position 1');
            expect((error as Error).message).toContain("'b'");
        }
    });

    it('rejects an empty vector at a position', () => {
        expect(() => fromDenseVectors([item('a')], [[]])).toThrow(EmbeddingShapeError);
    });
});

describe('resolveDimension', () => {
    it('reports the shared dimension', () => {
        const results = fromDenseVectors([item('a'), item('b')], [[0.1, 0.2], [0.3, 0.4]]);
        expect(resolveDimension(results)).toBe(2);
    });

    it('reports null for a mixed set rather than guessing', () => {
        // Not an error here: it is reported as null and rejected further down,
        // where the target index's expectation is actually known.
        const results = fromDenseVectors([item('a'), item('b')], [[0.1], [0.2, 0.3]]);
        expect(resolveDimension(results)).toBeNull();
    });

    it('reports null for an empty set', () => {
        expect(resolveDimension([])).toBeNull();
    });
});

// ── embedUsage ────────────────────────────────────────────────────────

describe('embedUsage', () => {
    const clip = (id: string, startMs: number, endMs: number): EmbeddingResult => ({
        id,
        vector: [0.1, 0.2],
        metadata: { dim: 2, scope: 'clip', startMs, endMs },
    });
    const whole = (id: string): EmbeddingResult => ({
        id,
        vector: [0.1, 0.2],
        metadata: { dim: 2, scope: 'whole' },
    });
    const itemOf = (id: string, modality: EmbedItem['modality']): EmbedItem => ({
        id,
        modality,
        content: {},
    });

    it('measures video by the furthest clip end, not the number of items', () => {
        // Marengo bills per minute of media. The item count prices a one-hour video
        // and a four-second clip identically, which is how async media embedding
        // came to be recorded at $0.
        const items = [itemOf('v1', 'video')];
        const results = [clip('v1', 0, 5000), clip('v1', 5000, 12_500)];

        const { usage, expected, incomplete } = embedUsage(items, results);

        expect(usage.videoSeconds).toBeCloseTo(12.5, 6);
        expect(expected).toEqual(['videoSeconds']);
        expect(incomplete).toEqual([]);
    });

    it('does not bill an overlapping window twice', () => {
        // Providers emit overlapping segments; summing clip lengths would charge
        // the same second more than once.
        const items = [itemOf('v1', 'video')];
        const results = [clip('v1', 0, 10_000), clip('v1', 5000, 10_000)];

        expect(embedUsage(items, results).usage.videoSeconds).toBeCloseTo(10, 6);
    });

    it('sums across items but keeps each item to its own clips', () => {
        const items = [itemOf('v1', 'video'), itemOf('v2', 'video')];
        const results = [clip('v1', 0, 4000), clip('v2', 0, 6000)];

        expect(embedUsage(items, results).usage.videoSeconds).toBeCloseTo(10, 6);
    });

    it('measures audio separately from video', () => {
        const items = [itemOf('a1', 'audio'), itemOf('v1', 'video')];
        const results = [clip('a1', 0, 30_000), clip('v1', 0, 20_000)];
        const { usage } = embedUsage(items, results);

        expect(usage.audioSeconds).toBeCloseTo(30, 6);
        expect(usage.videoSeconds).toBeCloseTo(20, 6);
    });

    it('counts image items, which bill per image', () => {
        const items = [itemOf('i1', 'image'), itemOf('i2', 'image')];
        const { usage, expected, incomplete } = embedUsage(items, [whole('i1'), whole('i2')]);

        expect(usage.images).toBe(2);
        expect(expected).toEqual(['images']);
        expect(incomplete).toEqual([]);
    });

    it('reports text tokens as unmeasured when the provider reported none', () => {
        const items = [itemOf('t1', 'text')];
        const { usage, expected } = embedUsage(items, [whole('t1')]);

        // Declared billable and NOT measured — the calculator turns that into an
        // explicit USAGE_UNAVAILABLE rather than a $0 embed.
        expect(usage.inputTokens).toBeUndefined();
        expect(expected).toEqual(['inputTokens']);
    });

    it('uses the provider token count when it reported one', () => {
        const items = [itemOf('t1', 'text')];
        const { usage, expected } = embedUsage(items, [whole('t1')], { reportedTokens: 812 });

        expect(usage.inputTokens).toBe(812);
        expect(expected).toEqual(['inputTokens']);
    });

    it('flags partial coverage rather than pricing only what was measured', () => {
        // One of two videos came back without clip ranges. Pricing the measured one
        // alone yields a total that is too small while looking complete.
        const items = [itemOf('v1', 'video'), itemOf('v2', 'video')];
        const { usage, incomplete } = embedUsage(items, [clip('v1', 0, 8000)]);

        // The measured floor is still recorded — it is true — but it is flagged so
        // the calculator will not price it as though it were the whole job.
        expect(usage.videoSeconds).toBeCloseTo(8, 6);
        expect(incomplete).toEqual(['videoSeconds']);
    });

    it('measures nothing for a media item with no clip ranges at all', () => {
        const items = [itemOf('v1', 'video')];
        const { usage, expected, incomplete } = embedUsage(items, [whole('v1')]);

        expect(usage.videoSeconds).toBeUndefined();
        expect(expected).toEqual(['videoSeconds']);
        expect(incomplete).toEqual(['videoSeconds']);
    });

    it('says nothing about modalities the job did not contain', () => {
        const items = [itemOf('i1', 'image')];
        const { usage, expected, incomplete } = embedUsage(items, [whole('i1')]);

        expect(usage.audioSeconds).toBeUndefined();
        expect(usage.videoSeconds).toBeUndefined();
        expect(expected).toEqual(['images']);
        expect(incomplete).toEqual([]);
    });
});


// ---------------------------------------------------------------------------
// Marengo Embed 3.0 — the shapes and the two documented hazards
// ---------------------------------------------------------------------------

/**
 * A Marengo 3.0 embedding, as documented.
 *
 * The fixture in `__tests__/fixtures/marengo-3-0-video-output.json` carries the
 * full six-entry envelope with its provenance caveat; these helpers build the same
 * entries inline so each hazard can be varied one field at a time.
 */
const marengoEntry = (over: Record<string, unknown> = {}) => ({
    embedding: [0.1, 0.2, 0.3, 0.4],
    embeddingOption: 'visual',
    embeddingScope: 'clip',
    startSec: 0,
    endSec: 4.2,
    ...over,
});

describe('normalizeItemEmbeddings — Marengo 3.0 `data` envelope', () => {
    /**
     * The hazard: each embedding arrives as `{"data": {...}}` — a single OBJECT —
     * while `COLLECTION_KEYS` includes `'data'` and previously expected an ARRAY
     * under it. The docs say only "the output is a list of objects", so which of
     * these three shapes reaches us is unspecified. Guessing one and being wrong
     * means nothing parses at all, so all three are accepted.
     */
    it('accepts a single `data` object', () => {
        const results = normalizeItemEmbeddings(item(), { data: marengoEntry() });
        expect(results).toHaveLength(1);
        expect(results[0]!.vector).toEqual([0.1, 0.2, 0.3, 0.4]);
    });

    it('accepts an array under `data`', () => {
        const payload = { data: [marengoEntry(), marengoEntry({ embeddingOption: 'audio' })] };
        const results = normalizeItemEmbeddings(item(), payload);
        expect(results).toHaveLength(2);
        expect(results.map((r) => r.metadata.embeddingOption)).toEqual(['visual', 'audio']);
    });

    it('accepts a top-level array of `data`-wrapped objects', () => {
        const payload = [{ data: marengoEntry() }, { data: marengoEntry({ embeddingOption: 'audio' }) }];
        const results = normalizeItemEmbeddings(item(), payload);
        expect(results).toHaveLength(2);
        expect(results.map((r) => r.metadata.embeddingOption)).toEqual(['visual', 'audio']);
    });

    it('keeps the sibling metadata when unwrapping `data`', () => {
        /**
         * `data` is in BOTH `COLLECTION_KEYS` and `VECTOR_KEYS`, so a naive recursion
         * would descend past the wrapper, find the `embedding` array, and return just
         * the floats — losing `embeddingOption` and `embeddingScope`, which sit
         * alongside it. Losing `embeddingOption` is not cosmetic: families share a
         * time range and are separated in the document id only by their
         * representation, so untagged vectors collide and overwrite each other.
         */
        const results = normalizeItemEmbeddings(item(), { data: marengoEntry() });
        expect(results[0]!.metadata.embeddingOption).toBe('visual');
        expect(results[0]!.metadata.scope).toBe('clip');
        expect(results[0]!.metadata.startMs).toBe(0);
        expect(results[0]!.metadata.endMs).toBe(4200);
    });

    it('still refuses an unparseable element inside a wrapped list', () => {
        /**
         * The regression guard for the unwrap itself. Flattening a list through the
         * unwrapper must not let an element that yields nothing disappear — the
         * provider returned N vectors, we would store N-1, and nothing would say so.
         * A shape error is the correct outcome.
         */
        const payload = [{ data: marengoEntry() }, { note: 'no floats here' }];
        expect(() => normalizeItemEmbeddings(item(), payload)).toThrow(EmbeddingShapeError);
    });
});

describe('normalizeItemEmbeddings — the endSec/endsec casing hazard', () => {
    /**
     * AWS's own pages disagree: the Marengo 2.7 model-parameters page spells the
     * response field `startsec`/`endsec`, the 3.0 page spells them
     * `startSec`/`endSec`. JavaScript key access is case-sensitive, so if the wire
     * format is the lowercase spelling then `entry['endSec']` is `undefined`, the
     * end never parses, and — before scope was read from the provider — every clip
     * of a whole video collapsed onto one document id.
     */
    it.each([
        ['3.0 camelCase', { startSec: 1.5, endSec: 3.25 }],
        ['2.7 lowercase', { startsec: 1.5, endsec: 3.25 }],
    ])('parses the %s spelling to the same milliseconds', (_label, timing) => {
        const entry = { embedding: [0.1, 0.2], embeddingScope: 'clip', ...timing };
        const [result] = normalizeItemEmbeddings(item(), { data: entry });
        expect(result!.metadata.startMs).toBe(1500);
        expect(result!.metadata.endMs).toBe(3250);
        expect(result!.metadata.scope).toBe('clip');
    });
});

describe('normalizeItemEmbeddings — scope is read, not inferred', () => {
    /**
     * Revision 3 inferred `segment` from the presence of bounds. That misclassifies
     * a clip vector whose timing failed to parse as a whole-asset embedding —
     * quietly, into the one index nobody would look in. Marengo echoes
     * `embeddingScope` on every embedding, so it is read.
     */
    it('maps `clip` to clip and `asset` to whole', () => {
        const clip = normalizeItemEmbeddings(item(), { data: marengoEntry() })[0]!;
        const asset = normalizeItemEmbeddings(item(), {
            data: marengoEntry({ embeddingScope: 'asset', startSec: undefined, endSec: undefined }),
        })[0]!;
        expect(clip.metadata.scope).toBe('clip');
        expect(asset.metadata.scope).toBe('whole');
    });

    it('trusts a declared clip scope even when timing did not parse', () => {
        // The whole point: unparseable timing must not silently change WHICH index
        // the vector belongs to. It stays a clip with no bounds, and the consumer's
        // `normalize_temporal` refuses it loudly at the write step.
        const entry = marengoEntry({ startSec: undefined, endSec: undefined });
        const [result] = normalizeItemEmbeddings(item(), { data: entry });
        expect(result!.metadata.scope).toBe('clip');
        expect(result!.metadata.startMs).toBeUndefined();
    });

    it('keeps bounds on a whole-asset embedding that carries them', () => {
        // Scope and bounds are independent facts; an asset-scoped embedding with a
        // range is not a contradiction and its range should not be discarded.
        const entry = marengoEntry({ embeddingScope: 'asset' });
        const [result] = normalizeItemEmbeddings(item(), { data: entry });
        expect(result!.metadata.scope).toBe('whole');
        expect(result!.metadata.endMs).toBe(4200);
    });

    it('falls back to inferring clip scope when the provider states none', () => {
        // Every non-Marengo provider still relies on this path.
        const entry = { embedding: [0.1, 0.2], startSec: 0, endSec: 2 };
        expect(normalizeItemEmbeddings(item(), entry)[0]!.metadata.scope).toBe('clip');
    });

    it('accepts the `fused` family verbatim', () => {
        // `fused` is Marengo's fourth family (cross-modal fusion). It is carried
        // through untranslated: mapping an option name to a canonical representation
        // belongs to the consumer that writes the vector, so this stays a faithful
        // record of what the provider said.
        const entry = marengoEntry({ embeddingOption: 'fused' });
        expect(normalizeItemEmbeddings(item(), { data: entry })[0]!.metadata.embeddingOption).toBe(
            'fused',
        );
    });
});

describe('normalizeItemEmbeddings — against the documented fixture', () => {
    /**
     * Pinned to `__tests__/fixtures/marengo-3-0-video-output.json`, which is
     * DOC-DERIVED and says so in its own `_readme`. It is not a substitute for a
     * captured response — it cannot settle which envelope shape or which casing the
     * wire actually uses, which is exactly why the normalizer accepts all of them.
     * What it does pin is the end-to-end result for the shape the docs describe.
     */
    it('yields six clip vectors across three families, in order', async () => {
        const fixture = (await import('../fixtures/marengo-3-0-video-output.json', {
            with: { type: 'json' },
        })) as unknown as { default: { output: unknown[] } };

        const results = normalizeItemEmbeddings(item(), fixture.default.output);

        expect(results).toHaveLength(6);
        expect(results.map((r) => r.metadata.embeddingOption)).toEqual([
            'visual',
            'visual',
            'audio',
            'audio',
            'transcription',
            'transcription',
        ]);
        expect(results.every((r) => r.metadata.scope === 'clip')).toBe(true);
        // Seconds → milliseconds, and the fractional boundary rounds cleanly.
        expect(results.map((r) => r.metadata.endMs)).toEqual([4200, 9600, 4200, 9600, 4200, 9600]);
    });

    it('gives each family a distinct time-range/option pair', async () => {
        /**
         * The collision this prevents: three families share every time range and are
         * separated in the document id only by their representation. If any entry
         * lost its `embeddingOption`, two vectors would compute the same id and one
         * would overwrite the other — silently, with the write reporting success.
         */
        const fixture = (await import('../fixtures/marengo-3-0-video-output.json', {
            with: { type: 'json' },
        })) as unknown as { default: { output: unknown[] } };

        const results = normalizeItemEmbeddings(item(), fixture.default.output);
        const identities = results.map(
            (r) => `${r.metadata.embeddingOption}:${r.metadata.startMs}-${r.metadata.endMs}`,
        );
        expect(new Set(identities).size).toBe(results.length);
    });
});
