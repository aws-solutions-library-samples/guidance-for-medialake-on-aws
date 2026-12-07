/**
 * The related-assets row's pure model — no components, no hooks.
 *
 * Separate from `RelatedAssetsSection.tsx` so that file exports only components:
 * mixing a component and a helper in one module breaks Fast Refresh for the whole
 * file, which is the same reason `identity-labels.ts` exists beside
 * `IdentityBadges.tsx`. It also makes the timecode reader testable without
 * rendering a card, a player or a router.
 */

import {
  edgePartsToSeconds,
  edgeTimeToSeconds,
  type EdgePartSeconds,
} from '@/shared/utils/edgeTime';

/** The relationship fields the row needs — a subset, so tests need no fixture. */
export interface RelatedAssetRelationship {
  relationshipId: string;
  /** The asset on the far end of the edge. */
  assetId: string;
  /** The relationship type's display label, resolved by the caller from the catalog. */
  label: string;
  metadata?: Record<string, unknown>;
  /**
   * Per EDGE, not per row: an incoming edge is owned by the other end, so a set
   * can legitimately mix unlinkable and fixed cards. Same rule the list rows use.
   */
  canUnlink: boolean;
}

/**
 * A time offset in milliseconds from a relationship's metadata, or `null`.
 *
 * Deliberately defensive, because there is no POPULATED shape to code against.
 * Three plausible encodings are accepted:
 *
 * - a plain millisecond number, which is what a future projection would most
 *   likely send;
 * - a numeric string, which is what an older frontend type declared
 *   (`metadata.timecodeStart?: string`);
 * - an OTIO object `{value, rate}`, which is what the schema's `timecode` field
 *   type actually compiles to — `rate` is required, and frames ÷ rate is seconds.
 *
 * Anything else — and, today, everything, because nothing on the wire pairs a time
 * with an asset on an entity page — returns `null`, and `null` renders nothing at
 * all rather than a misleading `00:00`. See `RelatedAssetsSection`'s doc for the
 * four blockers and what would have to change to make a marker BAR honest.
 */
export function relationshipTimecodeMs(
  metadata: Record<string, unknown> | undefined
): number | null {
  const raw = metadata?.timecodeStart;

  if (typeof raw === 'number') {
    return Number.isFinite(raw) && raw >= 0 ? raw : null;
  }

  if (typeof raw === 'string') {
    const trimmed = raw.trim();
    if (trimmed === '') return null;
    const parsed = Number(trimmed);
    return Number.isFinite(parsed) && parsed >= 0 ? parsed : null;
  }

  if (raw && typeof raw === 'object') {
    const { value, rate } = raw as { value?: unknown; rate?: unknown };
    if (
      typeof value === 'number' &&
      Number.isFinite(value) &&
      value >= 0 &&
      typeof rate === 'number' &&
      Number.isFinite(rate) &&
      rate > 0
    ) {
      return (value / rate) * 1000;
    }
  }

  return null;
}
/**
 * The IN point of this edge, in SECONDS, or `null`.
 *
 * Reads `startTime` — the key the news-persona pipeline actually writes onto a
 * `contains-interview` / `has-participant` edge — rather than the `timecodeStart` that
 * {@link relationshipTimecodeMs} looks for. That is why the module used to say "nothing on
 * the wire pairs a time with an asset on an entity page": the reader existed and was
 * pointed at a key nothing populates, so the caption never rendered.
 *
 * SECONDS, not milliseconds, deliberately: it feeds the asset route's `?t=` deep link,
 * which is in seconds, and converting once at the render site is safer than carrying two
 * units through the model. `relationshipTimecodeMs` keeps its own contract untouched —
 * `timecodeStart` is a different field with a different unit and an OTIO object form.
 */
export function relationshipStartSeconds(
  metadata: Record<string, unknown> | undefined
): number | null {
  return edgeTimeToSeconds(metadata?.startTime);
}

/**
 * The OUT point of this edge, in seconds, or `null`.
 *
 * `null` unless it is strictly above the in point: the asset route ignores a `te` that is
 * not, so emitting one would be a parameter that silently does nothing.
 */
export function relationshipEndSeconds(
  metadata: Record<string, unknown> | undefined
): number | null {
  const end = edgeTimeToSeconds(metadata?.endTime);
  if (end === null) return null;
  const start = relationshipStartSeconds(metadata);
  return start !== null && end <= start ? null : end;
}

/**
 * The parts of this edge (a joined interview's) in seconds, or `null`.
 * Every interview edge carries them when an ad break interrupted the interview.
 */
export function relationshipPartsSeconds(
  metadata: Record<string, unknown> | undefined
): EdgePartSeconds[] | null {
  return edgePartsToSeconds(metadata?.parts);
}
