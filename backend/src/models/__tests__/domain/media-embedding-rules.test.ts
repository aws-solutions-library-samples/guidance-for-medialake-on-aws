/**
 * Tests for the media-embedding contract rules.
 *
 * The reference check is the load-bearing one, and it is easy to reason about
 * backwards. The route authorizes the CALLER for `models:invoke` and the FUNCTION
 * ROLE for `s3:GetObject` on the pipeline bucket — the caller never reads the frame,
 * so its own S3 permissions are irrelevant by design. That is exactly why this check
 * has to exist: without it, "which objects can be embedded" is bounded only by what
 * the function's role happens to allow, and any caller could have the function read
 * anything inside that boundary on its behalf.
 *
 * The spill rules are tested on SHAPE rather than on serialized output, because that
 * is how the code decides — serializing to measure would allocate the megabytes the
 * budget exists to avoid, on the path where the payload is largest.
 */

import { describe, it, expect } from 'vitest';
import {
    CALIBRATED_GEOMETRIES,
    DEFAULT_GEOMETRY,
    INLINE_RESPONSE_BUDGET_BYTES,
    assertReferencesAllowed,
    buildManifest,
    estimatePayloadBytes,
    isCalibratedGeometry,
    mustSpillToArtifact,
    parseS3Reference,
    MediaReferenceNotAllowedError,
} from '../../domain/media-embedding.js';
import type { EmbedItem } from '../../domain/models.js';

const BUCKET = 'ml-dev-pipeline';

function imageItem(id: string): EmbedItem {
    return { id, modality: 'image', content: { s3Uri: `s3://${BUCKET}/frames/${id}.jpg` } };
}

describe('parseS3Reference', () => {
    it('splits a normal reference', () => {
        expect(parseS3Reference('s3://bucket/a/b.jpg')).toEqual({ bucket: 'bucket', key: 'a/b.jpg' });
    });

    it('returns null for an https url rather than throwing', () => {
        // https is a legal reference shape for the ASYNC path; it is the caller of
        // this function that decides whether a non-S3 reference is acceptable.
        expect(parseS3Reference('https://example.invalid/a.jpg')).toBeNull();
    });

    it('returns null for a bucket with no key', () => {
        expect(parseS3Reference('s3://bucket')).toBeNull();
        expect(parseS3Reference('s3://bucket/')).toBeNull();
    });

    it('returns null for an empty bucket', () => {
        expect(parseS3Reference('s3:///key')).toBeNull();
    });
});

describe('assertReferencesAllowed', () => {
    it('accepts references inside the pipeline bucket', () => {
        const items = [imageItem('f1'), imageItem('f2')];
        const refs = new Map(items.map((i) => [i.id, i.content!.s3Uri as string]));
        expect(() => assertReferencesAllowed(items, refs, BUCKET)).not.toThrow();
    });

    it('rejects a reference in another bucket', () => {
        const items = [imageItem('f1')];
        const refs = new Map([['f1', 's3://someone-elses-bucket/secret.jpg']]);
        expect(() => assertReferencesAllowed(items, refs, BUCKET)).toThrow(
            MediaReferenceNotAllowedError,
        );
    });

    it('rejects an https reference', () => {
        // Allowing it would make the inference function an arbitrary-URL fetcher
        // driven by request content.
        const items = [imageItem('f1')];
        const refs = new Map([['f1', 'https://example.invalid/frame.jpg']]);
        expect(() => assertReferencesAllowed(items, refs, BUCKET)).toThrow(
            MediaReferenceNotAllowedError,
        );
    });

    it('names the item, the reference and the allowed bucket', () => {
        const items = [imageItem('frame_12')];
        const refs = new Map([['frame_12', 's3://other/x.jpg']]);
        try {
            assertReferencesAllowed(items, refs, BUCKET);
            expect.unreachable();
        } catch (error) {
            const message = (error as Error).message;
            expect(message).toContain('frame_12');
            expect(message).toContain('s3://other/x.jpg');
            expect(message).toContain(BUCKET);
        }
    });

    it('ignores text items, which carry no reference', () => {
        const items: EmbedItem[] = [{ id: 'q', modality: 'text', content: { text: 'hi' } }];
        expect(() => assertReferencesAllowed(items, new Map(), BUCKET)).not.toThrow();
    });

    it('rejects a bucket whose name merely starts with the pipeline bucket', () => {
        // A prefix comparison would accept `<prefix>-<env>-pipeline-evil`. Exact match only.
        const items = [imageItem('f1')];
        const refs = new Map([['f1', `s3://${BUCKET}-evil/x.jpg`]]);
        expect(() => assertReferencesAllowed(items, refs, BUCKET)).toThrow(
            MediaReferenceNotAllowedError,
        );
    });
});

describe('geometry', () => {
    it('defaults to letterbox', () => {
        // The shot-comparison thresholds are calibrated on it; the other legal values return
        // valid-looking vectors that silently de-calibrate all of them.
        expect(DEFAULT_GEOMETRY).toBe('letterbox');
    });

    it('treats only letterbox as calibrated', () => {
        expect(isCalibratedGeometry('letterbox')).toBe(true);
        expect(isCalibratedGeometry('crop')).toBe(false);
        expect(isCalibratedGeometry('stretch')).toBe(false);
    });

    it('lists the default among the calibrated geometries', () => {
        expect(CALIBRATED_GEOMETRIES).toContain(DEFAULT_GEOMETRY);
    });
});

describe('the artifact spill decision', () => {
    it('keeps a small batch inline', () => {
        expect(mustSpillToArtifact(10, 384)).toBe(false);
    });

    it('keeps a full 256-item batch of 384-dim vectors inline', () => {
        // Worth stating because it is easy to assume otherwise: at DINOv2's width a
        // FULL batch estimates to roughly 2.1 MB, comfortably inside the 4 MB
        // budget. So with the 256 cap and a 384-dim model the spill never fires —
        // it is a safety net for wider vectors or a raised cap, not the normal path.
        // Which is the right shape: a caller windowing at 256 gets its vectors
        // inline and never pays an S3 round trip it did not need.
        expect(mustSpillToArtifact(256, 384)).toBe(false);
        expect(estimatePayloadBytes(256, 384)).toBeLessThan(INLINE_RESPONSE_BUDGET_BYTES);
    });

    it('spills once the payload would exceed the budget', () => {
        // Hitting Lambda's 6 MB response ceiling would fail the call AFTER the
        // inference had already been paid for, which is the failure the budget
        // exists to prevent.
        expect(mustSpillToArtifact(512, 384)).toBe(true);
    });

    it('uses a 4 MB budget', () => {
        expect(INLINE_RESPONSE_BUDGET_BYTES).toBe(4 * 1024 * 1024);
    });

    it('estimates generously rather than tightly', () => {
        // Over-estimating costs one unnecessary spill. Under-estimating costs a
        // failed response after the work is done.
        const actual = JSON.stringify(
            Array.from({ length: 20 }, (_, i) => ({
                id: `frame_${i}`,
                embedding: Array.from({ length: 384 }, () => 0.123456789),
            })),
        ).length;
        expect(estimatePayloadBytes(20, 384)).toBeGreaterThan(actual);
    });

    it('scales with both count and dimension', () => {
        expect(estimatePayloadBytes(10, 384)).toBeLessThan(estimatePayloadBytes(20, 384));
        expect(estimatePayloadBytes(10, 384)).toBeLessThan(estimatePayloadBytes(10, 768));
    });

    it('spills a smaller batch of very wide vectors', () => {
        expect(mustSpillToArtifact(64, 4096)).toBe(true);
    });
});

describe('buildManifest', () => {
    it('keys embeddings by item id, not position', () => {
        // An index means nothing once the payload has moved into an artifact the
        // caller reads separately from the request it sent.
        const manifest = buildManifest('dino', '1.0.0', 2, ['a', 'b'], [[1, 2], [3, 4]]);
        expect(manifest.embeddings).toEqual([
            { id: 'a', embedding: [1, 2] },
            { id: 'b', embedding: [3, 4] },
        ]);
    });

    it('records the model and version', () => {
        const manifest = buildManifest('dino', '1.0.0', 2, ['a'], [[1, 2]]);
        expect(manifest.modelId).toBe('dino');
        expect(manifest.modelVersion).toBe('1.0.0');
        expect(manifest.dimension).toBe(2);
    });

    it('omits modelVersion when there is none rather than writing null', () => {
        const manifest = buildManifest('dino', undefined, 2, ['a'], [[1, 2]]);
        expect('modelVersion' in manifest).toBe(false);
    });

    it('refuses to pair mismatched lengths by truncation', () => {
        // Truncating would produce a manifest that looks complete and attaches
        // nothing to the missing ids.
        expect(() => buildManifest('dino', '1.0.0', 2, ['a', 'b'], [[1, 2]])).toThrow(
            /refusing to build/i,
        );
    });
});
