/**
 * The five-tier status vocabulary for the Templates feature.
 *
 * Every job state and every resource status resolves to exactly one tier. The
 * set is closed at five on purpose: adding a sixth colour is how a status comes
 * to read better than it actually is, and re-tinting one state to look calmer is
 * the same bug with extra steps.
 *
 * Colour never appears here as a literal. Each tier resolves through the
 * `--tier-*` semantic tokens defined in `index.css`, which carry light and dark
 * values plus one shared tint recipe — so a pill and a banner cannot drift into
 * different washes of the same tier.
 */

/** The closed tier set. A sixth member is a design change, not a code change. */
export const STATUS_TIERS = ['success', 'moving', 'neutral', 'warning', 'danger'] as const;

export type StatusTier = (typeof STATUS_TIERS)[number];

/**
 * Job states (the contract defines exactly these eleven).
 *
 * `partial_failed` and `partial_rolled_back` are `warning`, not `danger`: part of
 * the work succeeded and the surface must not imply a total loss. `cancelled` is
 * `neutral` rather than `danger` — a deliberate stop is not a fault.
 */
export const JOB_STATE_TIERS = {
  pending: 'neutral',
  validating: 'moving',
  awaiting_bindings: 'warning',
  // An update parked on conflicts a person has to adjudicate. `warning` for the same
  // reason `awaiting_bindings` is: nothing is wrong, but nothing progresses either
  // until someone answers, and a calm tier would let it sit unnoticed.
  awaiting_conflict_resolution: 'warning',
  in_progress: 'moving',
  completed: 'success',
  partial_failed: 'warning',
  failed: 'danger',
  cancelled: 'neutral',
  rolled_back: 'neutral',
  partial_rolled_back: 'warning',
} as const satisfies Record<string, StatusTier>;

export type JobState = keyof typeof JOB_STATE_TIERS;

/**
 * Per-resource creation outcomes (the `create_status` axis).
 *
 * `created_inactive` is `warning`: the resource exists but is not live, and
 * showing it as success would misreport what the tenant actually has.
 */
export const RESOURCE_CREATE_STATUS_TIERS = {
  pending: 'neutral',
  created: 'success',
  created_inactive: 'warning',
  // The tenant already ran this resource, so the import adopted it instead of making a
  // second copy. A *success* — it is what the caller asked for — but distinguished from
  // `created` because nothing new exists, and a reader counting new resources would
  // otherwise be misled.
  reused: 'success',
  failed: 'danger',
  skipped: 'neutral',
} as const satisfies Record<string, StatusTier>;

/**
 * Per-resource rollback outcomes (the `rollback_status` axis).
 *
 * `retained_modified_since_import` is `warning`, not `success`: the resource was
 * deliberately left in place because the tenant changed it, which is an outcome
 * the operator needs to notice rather than a clean result.
 */
export const RESOURCE_ROLLBACK_STATUS_TIERS = {
  none: 'neutral',
  deleted: 'success',
  retained_modified_since_import: 'warning',
  refused: 'danger',
  not_deleted_never_created: 'neutral',
  not_deleted_never_attempted: 'neutral',
  // A deploy replaced this resource with the declared template version (a
  // declared supersede). `neutral`, not `success`: nothing here is an
  // outcome the operator caused or needs to act on — the successor job is
  // where the current state lives.
  superseded: 'neutral',
  // Created by this job, but another installation uses it now, so it was kept and
  // only this installation's use was removed. Correct, and worth noticing.
  retained_shared: 'warning',
} as const satisfies Record<string, StatusTier>;

/**
 * Per-resource update outcomes (the third axis — `update_status`).
 *
 * A separate axis rather than extra members on `create_status`, because an update must
 * never overwrite the record of the creation. Two tier choices worth stating:
 *
 * - `skipped_kept_mine` is `success`, not `warning`. The tenant chose to stay on their
 *   own version and the platform honoured it. Tinting the safe choice as a problem is
 *   how a surface teaches people to avoid it.
 * - `orphaned` is `warning`. The resource keeps running and nothing failed, but the
 *   template no longer maintains it — precisely the fact a reader would otherwise never
 *   discover.
 */
export const RESOURCE_UPDATE_STATUS_TIERS = {
  pending: 'neutral',
  updated: 'success',
  added: 'success',
  unchanged: 'neutral',
  skipped_kept_mine: 'success',
  orphaned: 'warning',
  // Released as the last consumer and removed from its destination.
  removed: 'neutral',
  // Already installed by another entry; this installation now shares it.
  adopted: 'success',
  // Both sides changed the same field. Not a failure — it is waiting on a decision.
  conflict: 'warning',
  refused: 'danger',
  failed: 'danger',
} as const satisfies Record<string, StatusTier>;

/** Tiers whose presentation includes motion. Only `moving` spins. */
export const MOVING_TIER: StatusTier = 'moving';

/**
 * Tailwind/CSS class recipe for a tier at a given weight.
 *
 * - `pill` — fills at 11%, borders at 22%
 * - `banner` — lower fill at 7.5%, stronger border at 27%
 *
 * The label always takes `--tier-*-ink` (the derived AA-safe value) while the
 * border takes `--tier-*-raw`. Blur is never applied here: every fill/ink pair
 * must hold with blur removed entirely, so legibility cannot depend on what is
 * behind the element.
 */
export function tierStyle(
  tier: StatusTier,
  weight: 'pill' | 'banner' = 'pill'
): { color: string; backgroundColor: string; borderColor: string } {
  const fillAlpha =
    weight === 'banner' ? 'var(--tier-banner-fill-alpha)' : 'var(--tier-fill-alpha)';
  const borderAlpha =
    weight === 'banner' ? 'var(--tier-banner-border-alpha)' : 'var(--tier-border-alpha)';

  return {
    // Derived ink, never the raw hue — the raw hue fails 4.5:1 on its own wash.
    color: `var(--tier-${tier}-ink)`,
    backgroundColor: `color-mix(in srgb, var(--tier-${tier}-raw) calc(${fillAlpha} * 100%), transparent)`,
    borderColor: `color-mix(in srgb, var(--tier-${tier}-raw) calc(${borderAlpha} * 100%), transparent)`,
  };
}

/** Glyph and border colour for a tier — redundant with the label, so raw. */
export function tierGlyphColor(tier: StatusTier): string {
  return `var(--tier-${tier}-raw)`;
}

/** Resolve a job state to its tier, falling back to `neutral` for an unknown one. */
export function tierForJobState(state: string): StatusTier {
  return (JOB_STATE_TIERS as Record<string, StatusTier>)[state] ?? 'neutral';
}

/**
 * Resolve a resource status to its tier across all three axes.
 *
 * Precedence is rollback, then update, then creation — the same order
 * `resource_status` uses on the backend, and for the same reasons. Rollback wins when
 * present and not `none`: once a resource has been rolled back, its rollback outcome is
 * the fact the operator is looking at, and showing the original creation outcome would
 * describe a state that no longer holds. Update wins next, on an update job's rows,
 * because that is what the row exists to report; it cannot mislead on an import job,
 * where the axis is never written.
 */
export function tierForResourceStatus(
  createStatus: string,
  rollbackStatus: string = 'none',
  updateStatus: string = ''
): StatusTier {
  if (rollbackStatus && rollbackStatus !== 'none') {
    return (
      (RESOURCE_ROLLBACK_STATUS_TIERS as Record<string, StatusTier>)[rollbackStatus] ?? 'neutral'
    );
  }
  if (updateStatus && updateStatus !== 'pending') {
    return (RESOURCE_UPDATE_STATUS_TIERS as Record<string, StatusTier>)[updateStatus] ?? 'neutral';
  }
  return (RESOURCE_CREATE_STATUS_TIERS as Record<string, StatusTier>)[createStatus] ?? 'neutral';
}
