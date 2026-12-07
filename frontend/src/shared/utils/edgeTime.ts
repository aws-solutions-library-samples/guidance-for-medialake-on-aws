/**
 * Reading a POSITION IN A PROGRAMME off a graph edge.
 *
 * A relationship's `metadata` blob is where the position of an appearance lives — not the
 * target entity. The same interview entity can be contained by more than one asset at
 * different offsets, so the offset is a property of the containment, and both surfaces
 * that render one read the edge:
 *
 * - the asset page's Entities panel, which seeks the player already on screen;
 * - the entity page's asset section, which deep-links to `/assets/{id}?t=`.
 *
 * Its own module, dependency-free, for one reason: the entity page's asset model is a pure
 * model and `shared/utils/format` imports `@/i18n`. Putting the parser there would drag a
 * provider into that model for one number, which is the same trade its `selectionLabel`
 * already refuses for one label.
 */

/**
 * An edge's time value → seconds, or `null` when it does not carry one.
 *
 * TWO SHAPES, because two producers write this field. `materialize-entity-graph` copies the
 * pipeline's own `start_time`, a timecode STRING (`"00:05:34.182"`), while a number of
 * seconds is the obvious thing for any other caller to send. `[hh:]mm:ss[.mmm]` and bare
 * seconds are the only accepted forms. Fractional seconds survive: an in-point 180 ms late
 * is audibly late.
 *
 * `null` for everything else — a negative, a `NaN`, an empty string, a malformed timecode —
 * is load-bearing rather than defensive. Callers render a seek affordance ONLY when this
 * returns a number, so an unreadable value degrades to "this row has no position" instead
 * of seeking to 0 and asserting the appearance is at the top of the programme. Most
 * relationship types (topics, organisations, affiliations) have no position at all, and
 * `mentions` deliberately carries none — someone merely named on air is not on screen.
 */
export function edgeTimeToSeconds(raw: unknown): number | null {
  if (typeof raw === 'number') return Number.isFinite(raw) && raw >= 0 ? raw : null;
  if (typeof raw !== 'string') return null;

  const trimmed = raw.trim();
  if (trimmed === '') return null;

  // Plain seconds as a string.
  if (/^\d+(\.\d+)?$/.test(trimmed)) return Number(trimmed);

  // [hh:]mm:ss[.mmm]
  const parts = trimmed.split(':');
  if (parts.length < 2 || parts.length > 3) return null;
  const nums = parts.map(Number);
  if (nums.some((n) => !Number.isFinite(n) || n < 0)) return null;
  const seconds =
    parts.length === 3 ? nums[0] * 3600 + nums[1] * 60 + nums[2] : nums[0] * 60 + nums[1];
  return Number.isFinite(seconds) ? seconds : null;
}

/** One timed part of an edge, in seconds. */
export interface EdgePartSeconds {
  startSeconds: number;
  endSeconds: number;
}

/**
 * An edge's `parts` (`[{startTime, endTime}]`, as the live reconcile writes for an
 * interview an ad break interrupted) in seconds, or `null` when there is none usable.
 * Parts whose end is not above their start are dropped.
 */
export function edgePartsToSeconds(raw: unknown): EdgePartSeconds[] | null {
  if (!Array.isArray(raw)) return null;
  const parts: EdgePartSeconds[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const { startTime, endTime } = item as { startTime?: unknown; endTime?: unknown };
    const startSeconds = edgeTimeToSeconds(startTime);
    const endSeconds = edgeTimeToSeconds(endTime);
    if (startSeconds === null || endSeconds === null || endSeconds <= startSeconds) continue;
    parts.push({ startSeconds, endSeconds });
  }
  parts.sort((a, b) => a.startSeconds - b.startSeconds);
  return parts.length > 0 ? parts : null;
}

/**
 * An interview edge's guest start (`guestStartTime`: the first cue of the first non-anchor
 * participant) in seconds, or `null` when absent or not strictly inside `(start, end)`.
 * An interview's links open there while the range still covers the lead-in (decision U7).
 */
export function edgeGuestSeconds(
  metadata: { guestStartTime?: unknown } | null | undefined,
  startSeconds: number | null,
  endSeconds: number | null
): number | null {
  const guest = edgeTimeToSeconds(metadata?.guestStartTime);
  if (guest === null || startSeconds === null || !(guest > startSeconds)) return null;
  return endSeconds === null || guest < endSeconds ? guest : null;
}
