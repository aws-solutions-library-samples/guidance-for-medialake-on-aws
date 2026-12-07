/**
 * Geometry value types shared by the pure projection helpers and the viewers.
 *
 * Kept separate from `types.ts` (the viewer-handle contract) so the pure
 * `geometry.ts` module has no dependency on React or the viewer interface and
 * can be unit-tested in isolation.
 */

export type { ContentRect, NormalizedPoint, PixelPoint } from './types';
export type { RegionBox } from '../../types/review';
