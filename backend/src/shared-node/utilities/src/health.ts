/**
 * Canonical health vocabulary — the Node binding of
 * `contracts/health/health-bands.json`.
 *
 * Every Media Lake surface reports health with these four bands and these five
 * lifecycle states: platform services, connectors, pipelines, model providers,
 * satellite regions. Before the contract existed this repo carried four divergent
 * vocabularies (`healthy|degraded|unavailable|unknown|not_configured`,
 * `healthy|degraded|error`, `green|yellow|red`, `healthy|degraded|unhealthy`) plus a
 * frontend shim whose only job was translating between two of them.
 *
 * Two separations are load-bearing:
 *
 * **Bands vs lifecycle.** A band answers "is the work getting done"; a lifecycle
 * answers "is this thing supposed to be working at all". A paused subject is idle by
 * choice, not degraded, so lifecycle is a separate field and the deliberate states
 * are excluded from rollups.
 *
 * **Rank vs severity.** Rollup uses `BAND_RANK`, a unique total order
 * (`healthy 0 < unknown 1 < degraded 2 < error 3`), so worst-rank-wins needs no
 * tie-break. `unknown` sits above `healthy` because silence is not health, and below
 * `degraded` because "we don't know" is weaker evidence than "we know something is
 * wrong". `BAND_SEVERITY` is the coarser axis for alarm routing, where `unknown` and
 * `degraded` deliberately collapse together.
 *
 * This file is duplicated by design: the frontend and this package cannot share a
 * module, so each binds the contract independently and a conformance test in each
 * asserts it matches. Those tests are what prevent a fifth vocabulary.
 */

/** The four canonical health bands. Nothing may emit any other string. */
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

/**
 * Unique total order for worst-rank-wins rollup. Uniqueness is what lets
 * {@link rollupBands} avoid a tie-break rule.
 */
export const BAND_RANK: Record<HealthBand, number> = {
    healthy: 0,
    unknown: 1,
    degraded: 2,
    error: 3,
};

/** Coarse operator-facing severity, for alarm routing and sort order. */
export const BAND_SEVERITY: Record<HealthBand, 'none' | 'warning' | 'critical'> = {
    healthy: 'none',
    unknown: 'warning',
    degraded: 'warning',
    error: 'critical',
};

/** Legacy strings accepted on input only. Nothing may emit these. */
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

/** Whether health signals are meaningful in a lifecycle state. */
export const LIFECYCLE_HEALTH_APPLIES: Record<Lifecycle, boolean> = {
    active: true,
    syncing: true,
    paused: false,
    provisioning: false,
    not_configured: false,
};

/**
 * Whether a subject in a lifecycle state contributes to a parent rollup. False for
 * the deliberate and transitional states, so an intentionally paused or undeployed
 * subject can never colour the platform band.
 */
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
 * Coerce an arbitrary value to a canonical band.
 *
 * Anything unrecognised — including `null`, `undefined` and the empty string —
 * resolves to `unknown`, never to `healthy`: an unparseable status is an absence of
 * evidence, and defaulting it green is how a broken reporter starts looking fine.
 */
export function resolveBand(value: unknown, fallback: HealthBand = 'unknown'): HealthBand {
    if (typeof value !== 'string') return fallback;
    const key = value.trim().toLowerCase();
    if (!key) return fallback;
    if (isHealthBand(key)) return key;
    return BAND_ALIASES[key] ?? fallback;
}

/**
 * Coerce an arbitrary value to a canonical lifecycle state.
 *
 * Unlike {@link resolveBand} the safe default is `active`: assuming a subject is
 * serving keeps its health in the rollup, which fails loud rather than silently
 * dropping a subject from the platform view.
 */
export function resolveLifecycle(value: unknown, fallback: Lifecycle = 'active'): Lifecycle {
    if (typeof value !== 'string') return fallback;
    const key = value.trim().toLowerCase();
    if (!key) return fallback;
    if (isLifecycle(key)) return key;
    return LIFECYCLE_ALIASES[key] ?? fallback;
}

/** The highest-ranked band in a list, or `healthy` when the list is empty. */
export function worstBand(bands: readonly unknown[]): HealthBand {
    const resolved = bands.map((band) => resolveBand(band));
    if (resolved.length === 0) return 'healthy';
    return resolved.reduce((worst, band) => (BAND_RANK[band] > BAND_RANK[worst] ? band : worst));
}

/** Alias of {@link worstBand} for call sites that read better as a rollup. */
export const rollupBands = worstBand;

export interface HealthSubject {
    id: string;
    band: HealthBand;
    lifecycle?: Lifecycle;
}

/**
 * Worst-rank-wins across subjects, excluding lifecycles that do not roll up.
 *
 * An empty contributing set returns `unknown`, not `healthy`: a platform where every
 * subject is paused or undeployed has told us nothing about whether it works, and
 * reporting that as green is the exact failure this vocabulary exists to prevent.
 */
export function rollupSubjects(subjects: readonly HealthSubject[]): HealthBand {
    const contributing = subjects
        .filter((subject) => LIFECYCLE_INCLUDE_IN_ROLLUP[resolveLifecycle(subject.lifecycle)])
        .map((subject) => subject.band);
    if (contributing.length === 0) return 'unknown';
    return worstBand(contributing);
}

/** Whether a computed band should be displayed at all for this lifecycle state. */
export function healthApplies(lifecycle: unknown): boolean {
    return LIFECYCLE_HEALTH_APPLIES[resolveLifecycle(lifecycle)];
}
