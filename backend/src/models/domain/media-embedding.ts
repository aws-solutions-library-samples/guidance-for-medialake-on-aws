/**
 * Media-embedding contract rules.
 *
 * Pure domain logic — no AWS SDK, no I/O. Everything here is a rule the route
 * applies before or after the transport call, kept separate from both so each rule
 * is testable on its own and none of them depends on a live Lambda.
 *
 * The rules exist because a media embedding differs from a text embedding in four
 * ways that all have to be handled at the boundary rather than discovered:
 *
 * 1. **The input is a reference, not a value.** So the reference has to be checked
 *    against what the function's role can actually read. A caller naming someone
 *    else's bucket must be told at validation, not have the function fail with
 *    AccessDenied that reads like an outage.
 * 2. **Preprocessing geometry is load-bearing.** The shot-comparison thresholds are calibrated
 *    on `letterbox`; `crop` and `stretch` return valid-looking vectors that
 *    silently de-calibrate every one of them.
 * 3. **The response can be large.** 256 items × 384 floats of JSON is comfortably
 *    past a safe inline budget, so the response spills to an artifact instead of
 *    hitting Lambda's 6 MB response ceiling — which would fail the whole call after
 *    the inference had already been paid for.
 * 4. **Which artifact version produced a vector matters.** Vectors from two model
 *    versions share a space only by coincidence.
 */

import type { EmbedItem } from './models.js';

/**
 * The geometry every shot-comparison threshold is calibrated on.
 *
 * Defaulted in ONE place, here, rather than in the request schema. A schema default
 * is invisible at the call site; a caller reading the API surface sees an optional
 * field and cannot tell that omitting it is the calibrated choice while setting it
 * to the other legal value quietly invalidates a page of thresholds.
 */
export const DEFAULT_GEOMETRY = 'letterbox';

/**
 * Geometries that preserve the calibration. Currently only one.
 *
 * `crop` and `stretch` are accepted by the schema but not by this list: they are
 * legal to *ask for* — a caller may be embedding for something other than
 * shot comparison — and the route warns rather than refusing. Refusing outright
 * would make this module the arbiter of use cases it does not know about.
 */
export const CALIBRATED_GEOMETRIES: readonly string[] = [DEFAULT_GEOMETRY];

/** Inline response budget, in bytes, before the response spills to an artifact. */
export const INLINE_RESPONSE_BUDGET_BYTES = 4 * 1024 * 1024;

/** Raised when an item names media the inference function's role cannot read. */
export class MediaReferenceNotAllowedError extends Error {
    readonly code = 'MEDIA_REFERENCE_NOT_ALLOWED';
    constructor(itemId: string, reference: string, allowedBucket: string) {
        super(
            `Item '${itemId}' names media outside the pipeline bucket: '${reference}'. ` +
                `Media embedding reads only from '${allowedBucket}', because the inference ` +
                "function's role grants nothing else. Stage the frame there first.",
        );
        this.name = 'MediaReferenceNotAllowedError';
    }
}

/**
 * Parse an `s3://bucket/key` reference into its parts, or null if it is not one.
 *
 * https URLs return null rather than throwing: they are a legal reference shape for
 * the async path, and it is the CALLER of this function that decides whether a
 * non-S3 reference is acceptable here.
 */
export function parseS3Reference(reference: string): { bucket: string; key: string } | null {
    if (!reference.startsWith('s3://')) return null;
    const remainder = reference.slice('s3://'.length);
    const slash = remainder.indexOf('/');
    if (slash <= 0 || slash === remainder.length - 1) return null;
    return { bucket: remainder.slice(0, slash), key: remainder.slice(slash + 1) };
}

/**
 * Reject items whose media lives outside the pipeline bucket.
 *
 * The design's reasoning, kept because it is easy to get backwards: the route
 * authorizes the **caller** for `models:invoke` and the **function role** for
 * `s3:GetObject` on the pipeline bucket's tenant prefix. The caller's own S3
 * permissions are irrelevant by design — it never reads the frame. That is exactly
 * why this check has to exist: without it, "which objects can be embedded" would be
 * bounded only by what the function's role happens to allow, and any caller could
 * have the function read anything inside that boundary on its behalf.
 *
 * An https reference is refused on this path too. It would make the function an
 * arbitrary-URL fetcher driven by request content.
 */
export function assertReferencesAllowed(
    items: readonly EmbedItem[],
    references: ReadonlyMap<string, string>,
    pipelineBucket: string,
): void {
    for (const item of items) {
        if (item.modality === 'text') continue;
        const reference = references.get(item.id);
        if (reference === undefined) continue;
        const parsed = parseS3Reference(reference);
        if (parsed === null || parsed.bucket !== pipelineBucket) {
            throw new MediaReferenceNotAllowedError(item.id, reference, pipelineBucket);
        }
    }
}

/**
 * Whether a geometry keeps the shot-comparison thresholds meaningful.
 *
 * Returned rather than enforced so the route can warn on the record without
 * refusing the call — see {@link CALIBRATED_GEOMETRIES}.
 */
export function isCalibratedGeometry(geometry: string): boolean {
    return CALIBRATED_GEOMETRIES.includes(geometry);
}

/**
 * Estimate the serialized size of an embedding payload without serializing it.
 *
 * `JSON.stringify` on the real payload would allocate the very megabytes the budget
 * exists to avoid, and it would do so on the path where the payload is largest.
 *
 * The estimate is deliberately generous — a float serializes to at most ~20 bytes
 * plus a separator — because the cost of over-estimating is one artifact spill that
 * was not strictly needed, while the cost of under-estimating is a failed response
 * after the inference has already been paid for.
 */
export function estimatePayloadBytes(count: number, dimension: number): number {
    const BYTES_PER_FLOAT = 22;
    const BYTES_PER_ITEM_OVERHEAD = 120;
    return count * (dimension * BYTES_PER_FLOAT + BYTES_PER_ITEM_OVERHEAD);
}

/**
 * Whether a response of this size must spill to an artifact rather than inline.
 *
 * Decided from the SHAPE (count × dimension), not from a serialized string, so the
 * decision is made before the large object exists.
 */
export function mustSpillToArtifact(count: number, dimension: number): boolean {
    return estimatePayloadBytes(count, dimension) > INLINE_RESPONSE_BUDGET_BYTES;
}

/** One embedding in the artifact manifest. */
export interface ManifestEntry {
    id: string;
    embedding: number[];
}

/**
 * Build the artifact manifest body for a spilled response.
 *
 * Item ids, never positional indices. The design is explicit about this and the
 * reason survives restating: an index means nothing once the payload has moved into
 * an artifact the caller reads separately from the request it sent, and a consumer
 * that re-zipped by position would be one reordering away from attaching every
 * vector to the wrong frame.
 */
export function buildManifest(
    modelId: string,
    modelVersion: string | undefined,
    dimension: number,
    ids: readonly string[],
    embeddings: readonly number[][],
): { modelId: string; modelVersion?: string; dimension: number; embeddings: ManifestEntry[] } {
    if (ids.length !== embeddings.length) {
        throw new Error(
            `buildManifest received ${ids.length} ids and ${embeddings.length} embeddings; ` +
                'refusing to build a manifest that pairs them by truncation.',
        );
    }
    return {
        modelId,
        ...(modelVersion ? { modelVersion } : {}),
        dimension,
        embeddings: ids.map((id, index) => ({ id, embedding: embeddings[index]! })),
    };
}
