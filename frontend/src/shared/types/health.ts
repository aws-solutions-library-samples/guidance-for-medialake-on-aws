/**
 * Canonical health vocabulary — the frontend binding of
 * `contracts/health/health-bands.json`.
 *
 * One set of words for "broken" across connectors, pipelines, model providers,
 * satellite regions and platform services. Four vocabularies existed before this
 * contract, and a `fleetHealth` shim in the connectors feature existed purely to
 * translate between two of them — four chances to misread a screen during an
 * incident. That shim is gone; this module replaced it.
 *
 * Two separations matter for the UI specifically:
 *
 * **Bands vs lifecycle.** A band answers "is the work getting done"; a lifecycle
 * answers "is this thing supposed to be working at all". A paused connector is idle
 * by choice, not degraded, so lifecycle renders as a neutral overlay and is excluded
 * from rollups — which is what stops a "what's wrong" view filling up with things
 * that are deliberately switched off.
 *
 * **Rank vs severity.** `BAND_RANK` is a unique total order
 * (`healthy 0 < unknown 1 < degraded 2 < error 3`) so worst-rank-wins needs no
 * tie-break. `unknown` sits above `healthy` because silence is not health, and below
 * `degraded` because a known warning should always win over a silence.
 *
 * A conformance test in `__tests__/health.test.ts` diffs this file against the
 * contract. It is the only thing keeping them in step, and what prevents a fifth
 * vocabulary.
 */

/** The four canonical health bands. Nothing may render or send any other string. */
export const HEALTH_BANDS = ['healthy', 'unknown', 'degraded', 'error'] as const;
export type HealthBand = (typeof HEALTH_BANDS)[number];

/** The five canonical lifecycle states. Orthogonal to {@link HealthBand}. */
export const LIFECYCLES = [
  'active',
  'syncing',
  'paused',
  'provisioning',
  'not_configured',
] as const;
export type Lifecycle = (typeof LIFECYCLES)[number];

export type BandSeverity = 'none' | 'warning' | 'critical';

/** Unique total order for worst-rank-wins rollup. */
export const BAND_RANK: Record<HealthBand, number> = {
  healthy: 0,
  unknown: 1,
  degraded: 2,
  error: 3,
};

/** Coarse severity, for sort order and alarm-style emphasis. */
export const BAND_SEVERITY: Record<HealthBand, BandSeverity> = {
  healthy: 'none',
  unknown: 'warning',
  degraded: 'warning',
  error: 'critical',
};

/**
 * Fill colour per band, as semantic token vars so bands track the active theme.
 *
 * Lives here rather than in the charts module for the same reason the vocabulary
 * itself does: one set of words for "broken" is only half the job if every surface
 * picks its own colours for them. A tenant-facing health summary added later must
 * paint `degraded` the same as this one does, and the way to guarantee that is for
 * there to be exactly one map. The charts module stays domain-agnostic and receives
 * a colour resolver from its caller.
 *
 * `unknown` is deliberately grey rather than a shade of yellow. It shares a
 * *severity* with `degraded` but not a meaning — degraded is a measured problem,
 * unknown is the absence of a measurement, and an operator scanning a wall of
 * strips needs to tell "this is failing" from "we have not heard from this" at a
 * glance.
 */
export const BAND_COLOR_TOKENS: Record<HealthBand, string> = {
  healthy: 'var(--color-success)',
  unknown: 'var(--dt-status-neutral-text)',
  degraded: 'var(--color-warning)',
  error: 'var(--color-danger)',
};

/** Background/foreground token pair per band, for badges and chips. */
export const BAND_STATUS_CLASSES: Record<HealthBand, string> = {
  healthy: 'bg-status-success-bg text-status-success-text',
  unknown: 'bg-status-neutral-bg text-status-neutral-text',
  degraded: 'bg-status-warning-bg text-status-warning-text',
  error: 'bg-status-error-bg text-status-error-text',
};

/**
 * Legacy strings accepted on input only, so a surface that has not been converted
 * yet still renders correctly. Nothing may emit these.
 */
export const BAND_ALIASES: Record<string, HealthBand> = {
  green: 'healthy',
  ok: 'healthy',
  up: 'healthy',
  unreported: 'unknown',
  stale: 'unknown',
  no_data: 'unknown',
  yellow: 'degraded',
  warning: 'degraded',
  warn: 'degraded',
  unhealthy: 'error',
  red: 'error',
  unavailable: 'error',
  failed: 'error',
  down: 'error',
};

export const LIFECYCLE_ALIASES: Record<string, Lifecycle> = {
  enabled: 'active',
  running: 'active',
  backfilling: 'syncing',
  inactive: 'paused',
  disabled: 'paused',
  suspended: 'paused',
  creating: 'provisioning',
  pending: 'provisioning',
  not_deployed: 'not_configured',
  absent: 'not_configured',
};

/** Whether a computed band is meaningful, and therefore worth displaying. */
export const LIFECYCLE_HEALTH_APPLIES: Record<Lifecycle, boolean> = {
  active: true,
  syncing: true,
  paused: false,
  provisioning: false,
  not_configured: false,
};

/** Whether a subject contributes to a parent rollup. */
export const LIFECYCLE_INCLUDE_IN_ROLLUP: Record<Lifecycle, boolean> = {
  active: true,
  syncing: true,
  paused: false,
  provisioning: false,
  not_configured: false,
};

const isHealthBand = (value: string): value is HealthBand =>
  (HEALTH_BANDS as readonly string[]).includes(value);

const isLifecycle = (value: string): value is Lifecycle =>
  (LIFECYCLES as readonly string[]).includes(value);

/**
 * Coerce an API value to a canonical band.
 *
 * Anything unrecognised resolves to `unknown`, never `healthy`: an unparseable
 * status is an absence of evidence, and rendering it green is how a broken reporter
 * starts looking fine on a dashboard.
 */
export function resolveBand(value: unknown, fallback: HealthBand = 'unknown'): HealthBand {
  if (typeof value !== 'string') return fallback;
  const key = value.trim().toLowerCase();
  if (!key) return fallback;
  if (isHealthBand(key)) return key;
  return BAND_ALIASES[key] ?? fallback;
}

/**
 * Coerce an API value to a canonical lifecycle state.
 *
 * Defaults to `active`, which keeps the subject in the rollup — failing loud rather
 * than silently dropping it from the platform view.
 */
export function resolveLifecycle(value: unknown, fallback: Lifecycle = 'active'): Lifecycle {
  if (typeof value !== 'string') return fallback;
  const key = value.trim().toLowerCase();
  if (!key) return fallback;
  if (isLifecycle(key)) return key;
  return LIFECYCLE_ALIASES[key] ?? fallback;
}

/** The highest-ranked band in a list, or `healthy` when empty. */
export function worstBand(bands: readonly unknown[]): HealthBand {
  const resolved = bands.map((band) => resolveBand(band));
  if (resolved.length === 0) return 'healthy';
  return resolved.reduce((worst, band) => (BAND_RANK[band] > BAND_RANK[worst] ? band : worst));
}

export interface HealthSubject {
  id: string;
  band: HealthBand;
  lifecycle?: Lifecycle;
}

/**
 * Worst-rank-wins across subjects, excluding lifecycles that do not roll up.
 *
 * Returns `unknown` when nothing contributes — a platform where every subject is
 * paused or undeployed has told us nothing, and a green banner would be a lie.
 */
export function rollupSubjects(subjects: readonly HealthSubject[]): HealthBand {
  const contributing = subjects
    .filter((subject) => LIFECYCLE_INCLUDE_IN_ROLLUP[resolveLifecycle(subject.lifecycle)])
    .map((subject) => subject.band);
  if (contributing.length === 0) return 'unknown';
  return worstBand(contributing);
}

/** Whether to show a band at all, or a neutral lifecycle overlay instead. */
export function healthApplies(lifecycle: unknown): boolean {
  return LIFECYCLE_HEALTH_APPLIES[resolveLifecycle(lifecycle)];
}

/**
 * i18n key suffix for a band, so labels are translated rather than hardcoded.
 * Callers resolve `t(`common:HEALTH.BAND.${bandLabelKey(band)}`)` — the labels live
 * in the `common` namespace because every surface needs them, not just one.
 */
export function bandLabelKey(band: HealthBand): string {
  return band.toUpperCase();
}

/** i18n key suffix for a lifecycle state. */
export function lifecycleLabelKey(lifecycle: Lifecycle): string {
  return lifecycle.toUpperCase();
}
