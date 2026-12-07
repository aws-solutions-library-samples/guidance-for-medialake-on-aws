/**
 * Entity-view renderer telemetry — all net-new.
 *
 * **Why a sibling module and not `utils/performanceMonitor.ts`:** that module is
 * a memory-leak detector — `startMonitoring` / `stopMonitoring` /
 * `getCurrentMemoryUsage` / `forceGarbageCollection` around a 30s heap-growth
 * interval. It has no marks, no measures, and no event emission, so there was
 * nothing here to extend; folding page-render instrumentation into it would give
 * one singleton two unrelated jobs. This module owns the renderer's signals and
 * leaves the memory monitor single-purpose.
 *
 * Sink is `logger` from `@/utils/logger` (`console.*` is banned repo-wide). Marks
 * and measures are also written to the User Timing buffer when the API is
 * present, so a real browser profile shows them alongside the log line.
 *
 * **Every `performance.*` / `PerformanceObserver` access is guarded.** jsdom
 * implements only part of the API (no `largest-contentful-paint` entry type, and
 * `PerformanceObserver` may be absent entirely), and a missing API must degrade
 * silently — telemetry may never throw during render.
 */

import { logger } from '@/utils/logger';

/** Log prefix shared by every renderer signal, so one filter finds them all. */
const LOG_PREFIX = '[EntityView]';

/**
 * The resolution identity every signal is tagged with, so a timing can be traced
 * back to the exact definition that produced it.
 */
export interface ViewTelemetryContext {
  entityId: string;
  entityType?: string | null;
  scope?: string | null;
  version?: number | null;
  rung?: string | null;
}

/** The page regions that emit render-complete markers. */
export type ViewRegion = 'identity-rail' | 'content-region' | 'header';

// Capability guards

/**
 * The `performance` object, but only when it can do what the caller needs.
 * Returns `null` under jsdom-shaped environments that lack the method.
 */
function timingApi(method: 'mark' | 'measure' | 'now'): Performance | null {
  if (typeof performance === 'undefined') return null;
  const candidate = performance as Performance & Record<string, unknown>;
  return typeof candidate[method] === 'function' ? performance : null;
}

/** Whether `PerformanceObserver` exists AND advertises the entry type. */
function observerSupports(entryType: string): boolean {
  if (typeof PerformanceObserver === 'undefined') return false;
  const supported = (PerformanceObserver as unknown as { supportedEntryTypes?: string[] })
    .supportedEntryTypes;
  // An observer without `supportedEntryTypes` is old but usable; `observe` is
  // wrapped in try/catch either way.
  return !Array.isArray(supported) || supported.includes(entryType);
}

/** Write a User Timing mark, swallowing anything the environment objects to. */
function safeMark(name: string): void {
  const perf = timingApi('mark');
  if (!perf) return;
  try {
    perf.mark(name);
  } catch {
    // A full/absent timing buffer must never break a render.
  }
}

/**
 * Measure between two marks and return the duration in ms, or `null` when the
 * environment cannot measure (or the start mark was never written).
 */
function safeMeasure(name: string, startMark: string, endMark: string): number | null {
  const perf = timingApi('measure');
  if (!perf) return null;
  try {
    const entry = perf.measure(name, startMark, endMark);
    // Older implementations return void from `measure`.
    if (entry && typeof entry.duration === 'number') return entry.duration;
    const entries = typeof perf.getEntriesByName === 'function' ? perf.getEntriesByName(name) : [];
    const last = entries[entries.length - 1];
    return last && typeof last.duration === 'number' ? last.duration : null;
  } catch {
    return null;
  }
}

/** `performance.now()` when available, else `null` (never `Date.now`: different clock). */
function nowMs(): number | null {
  const perf = timingApi('now');
  if (!perf) return null;
  try {
    return perf.now();
  } catch {
    return null;
  }
}

// Mark naming

const regionStartMark = (region: ViewRegion, entityId: string) =>
  `entity-view:${entityId}:region:${region}:start`;
const regionEndMark = (region: ViewRegion, entityId: string) =>
  `entity-view:${entityId}:region:${region}:end`;
const sectionStartMark = (sectionId: string, entityId: string) =>
  `entity-view:${entityId}:section:${sectionId}:start`;
const sectionEndMark = (sectionId: string, entityId: string) =>
  `entity-view:${entityId}:section:${sectionId}:end`;

// Region markers

/** Mark the start of a region's render. Pair with {@link markRegionComplete}. */
export function markRegionStart(region: ViewRegion, context: ViewTelemetryContext): void {
  safeMark(regionStartMark(region, context.entityId));
}

/**
 * Mark a region render-complete and emit its duration.
 *
 * `ms` is `null` when the environment cannot measure — reported honestly rather
 * than filled with a fabricated number.
 */
export function markRegionComplete(region: ViewRegion, context: ViewTelemetryContext): void {
  const start = regionStartMark(region, context.entityId);
  const end = regionEndMark(region, context.entityId);
  safeMark(end);
  const ms = safeMeasure(`entity-view:region:${region}`, start, end);
  logger.info(`${LOG_PREFIX} region render complete`, { region, ms, ...context });
}

// Section timings

/** Mark the start of one section's render. */
export function markSectionStart(sectionId: string, context: ViewTelemetryContext): void {
  safeMark(sectionStartMark(sectionId, context.entityId));
}

/** Mark one section render-complete and emit its duration + component key. */
export function markSectionComplete(
  sectionId: string,
  component: string,
  context: ViewTelemetryContext
): void {
  const start = sectionStartMark(sectionId, context.entityId);
  const end = sectionEndMark(sectionId, context.entityId);
  safeMark(end);
  const ms = safeMeasure(`entity-view:section:${sectionId}`, start, end);
  logger.info(`${LOG_PREFIX} section render complete`, { sectionId, component, ms, ...context });
}

// Content-region LCP

/**
 * Observe Largest Contentful Paint and report it only when the winning element
 * is inside the content region.
 *
 * Browser LCP is page-GLOBAL: there is no per-region LCP primitive, so the
 * region figure is derived by element attribution — each entry carries the
 * `element` it painted, and an entry whose element is not contained by
 * `container` is ignored. Two honest limits:
 *
 * - jsdom does not implement the `largest-contentful-paint` entry type at all,
 *   so under test this wires the observer and reports nothing. The wiring (and
 *   the containment filter) is what the tests pin — never a value.
 * - LCP entries carry no `element` when the element has been removed from the
 *   DOM by the time the entry is delivered; those are ignored rather than
 *   attributed to the region on a guess.
 *
 * @returns a disposer. Always safe to call, even when nothing was observed.
 */
export function observeContentRegionLcp(
  container: Element | null,
  context: ViewTelemetryContext
): () => void {
  if (!container || !observerSupports('largest-contentful-paint')) return () => {};

  let observer: PerformanceObserver | undefined;
  try {
    observer = new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        const element = (entry as PerformanceEntry & { element?: Element | null }).element;
        // No element (detached by delivery time) or outside the region: not ours.
        if (!element || !container.contains(element)) continue;
        logger.info(`${LOG_PREFIX} content-region LCP`, {
          ms: entry.startTime,
          elementTag: element.tagName.toLowerCase(),
          ...context,
        });
      }
    });
    observer.observe({ entryTypes: ['largest-contentful-paint'] });
  } catch {
    // Unsupported entry type on this engine — degrade silently.
    return () => {};
  }

  return () => {
    try {
      observer?.disconnect();
    } catch {
      // Already disconnected / torn down.
    }
  };
}

// Navigation + interaction events

/**
 * A pivot navigation: the consumer moved from one entity page to another through
 * the renderer (the relationship-row click path), rather than arriving fresh.
 */
export function trackPivotNavigation(params: {
  fromEntityId: string;
  toEntityId: string;
  /** What was clicked, e.g. `relationship-row` or `ancestry-breadcrumb`. */
  via: string;
  relationshipType?: string;
}): void {
  logger.info(`${LOG_PREFIX} pivot navigation`, { ...params, ms: nowMs() });
}

/**
 * A navigation from an entity page into the bespoke asset detail screen — the asset
 * tile / asset row click path.
 *
 * **A sibling of {@link trackPivotNavigation}, not a use of it.** That signal is
 * entity-shaped: an `assetId` in its `toEntityId` fits mechanically and is a lie in the
 * log, and a pivot metric that cannot separate entity→entity from entity→asset answers
 * neither question. The field is named `assetId` so the payload says what it carries.
 *
 * `via` literals: `asset-card` (a gallery tile) and `asset-row` (a table row).
 */
export function trackAssetNavigation(params: {
  fromEntityId: string;
  assetId: string;
  /** What was clicked: `asset-card` or `asset-row`. */
  via: string;
  /** The role the asset plays relative to the entity — the edge's type. */
  relationshipType?: string;
}): void {
  logger.info(`${LOG_PREFIX} asset navigation`, { ...params, ms: nowMs() });
}

/**
 * Jump-chip usage. Called by `JumpBar` on activation.
 *
 * `groupId` is the group's **`id`**, not its label or its `chipLabel`: the two
 * labels are author-entered and mutable, so a metric keyed on either would not
 * aggregate across a rename.
 */
export function trackJumpChip(groupId: string): void {
  logger.info(`${LOG_PREFIX} jump chip`, { groupId, ms: nowMs() });
}

// Resolution events

/**
 * The resolution rung this render used — the client counterpart to the
 * server-side rung metric. Emitted once per resolved render, including the
 * fallback rung (a fallback IS a render).
 */
export function trackResolutionRung(context: ViewTelemetryContext): void {
  logger.info(`${LOG_PREFIX} resolution rung`, { ...context });
}

/**
 * The context summary's echoed view version disagreed with the resolved
 * definition — a publish landed between the two reads. Emitted exactly once per
 * page open (the renderer's reconciliation is one-shot by construction).
 */
export function trackVersionMismatch(params: {
  entityId: string;
  entityType?: string | null;
  echoedScope: string | null;
  echoedVersion: number | null;
  resolvedScope: string | null;
  resolvedVersion: number | null;
  /** Whether a by-version reconciliation refetch was armed. */
  refetched: boolean;
}): void {
  logger.warn(`${LOG_PREFIX} view version mismatch`, { ...params });
}
