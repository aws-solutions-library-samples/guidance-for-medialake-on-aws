/**
 * Update availability — the one wire shape, mirrored for the client.
 *
 * The single answer to "you are on version X, a newer one is available, here is
 * how to act". Any resource that has a version embeds this under its status as
 * `status.updateAvailability`; one shared chip renders it. The backend owns the
 * computation (AR30) — nothing here caches an `update_available` flag; a
 * consumer asks the owning endpoint and renders what it gets.
 *
 * Kept in lockstep with `shared_utilities/update_availability.py`. The value
 * strings are the contract: changing one breaks a chip.
 */

/** The closed, shared vocabulary. `update_available` is the only state that nudges. */
export type UpdateAvailabilityState =
  'current' | 'update_available' | 'no_lineage' | 'source_unavailable';

/** Why a `source_unavailable` source stopped resolving — as much as may be said. */
export type SourceState = 'deprecated' | 'unavailable';

/** How an update lands, per resource family — the discriminator the UI switches on. */
export type RemedyKind =
  'template_update' | 'node_version_bump' | 'new_version' | 'connector_upgrade';

/** The route to the action, present only when there is one to take. */
export interface UpdateAvailabilityRemedy {
  kind: RemedyKind;
  /** `template_update` — the import job the diff+deploy UI hangs off. */
  sourceJobId?: string;
  /** `node_version_bump` / `new_version` — the version to move to. */
  suggestedVersion?: string;
  /** `node_version_bump` — an opaque catalog-supplied field transform for a breaking bump. */
  migration?: Record<string, unknown> | null;
}

/** One resource's update-availability answer. Computed live, never stored. */
export interface UpdateAvailability {
  state: UpdateAvailabilityState;
  /** What the resource is on; absent when unknowable. */
  currentVersion?: string;
  /** Newest eligible version — present only with `update_available`. */
  latestVersion?: string;
  /** Major bump / migration needed. Advisory; the remedy carries the how. */
  hasBreakingChanges?: boolean;
  /** The source/node is retired but the resource keeps running. */
  deprecated?: boolean;
  deprecationMessage?: string | null;
  /** Only with `source_unavailable` — why, to the degree owed. */
  sourceState?: SourceState;
  /** Present only when actionable. */
  remedy?: UpdateAvailabilityRemedy;
}

/** True iff this answer should render a nudge. Absence is the signal's other half. */
export function isUpdateAvailable(ua: UpdateAvailability | undefined): boolean {
  return ua?.state === 'update_available' && !!ua.latestVersion;
}
