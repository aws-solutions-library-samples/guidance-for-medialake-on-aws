/**
 * Shared fixtures for the layout suites.
 *
 * Not a test file (it matches no `*.test.*` glob, so vitest never collects it) —
 * the same arrangement `src/authorization/__tests__/fixtures.ts` uses.
 *
 * The `vi.mock` calls stay in each test file: they are hoisted per module graph, so
 * a shared module cannot install them. What lives here is everything that would
 * otherwise be copied verbatim three times — the response envelope, the summary and
 * resolve documents, and the driveable `IntersectionObserver`.
 *
 * **Every resolve fixture is ENVELOPED.** `json_response` in the shared-utilities
 * layer always wraps as `{data, meta}`, so a bare fixture would pin a wire contract
 * that does not exist.
 */

import { act } from '@testing-library/react';
import { ApiError } from '@/shared/api/errors';
import type { ContextSummary, ContextSummaryActionSlot } from '../../api';
import type { ResolvedView, ViewDefinitionBody } from '../types';

export const ENTITY_ID = 'ent-1';

export const ENTITY_PAYLOAD = {
  data: { entityId: ENTITY_ID, entityTypeId: 'person', name: 'Ada Lovelace' },
};

/** The response envelope `json_response` always writes. */
export function envelope<T>(payload: T) {
  return { data: payload, meta: { requestId: 'req-test', timestamp: '2024-01-01T00:00:00Z' } };
}

/** A context summary with stated counts. Enveloped, like the transport returns it. */
export function summary(counts: Partial<ContextSummary['counts']> = {}) {
  return envelope(
    summaryDoc({ counts: { relationships: [], assets: { total: 0, byType: [] }, ...counts } })
  );
}

/**
 * The live server's `actions` shape for a caller with no entity permissions.
 *
 * `context_summary.py` always emits **these four keys** — never a subset and never
 * an empty object — so this, not `{}`, is the default a row inherits when it does
 * not care about capabilities. `{}` means something different and much rarer: the
 * affordances were **not evaluated** (an absent key is fail-closed, not `false`), a
 * state only a future/partial server produces. Rows that test that distinction pass
 * `actions: {}` explicitly.
 *
 * There were FIVE. `runWorkflow` joined later and has been removed: the action-slots change
 * deleted its only readers (`shouldRenderWorkflowMenu` / `canRunWorkflow`) because a
 * tenant-wide "some workflow exists" draws a menu item for a workflow that has since been
 * deleted — a broken affordance that must never ship. The per-slot `actionSlots` answer
 * replaced it; every key here is now a plain permission read.
 */
export const SERVER_ACTIONS_NONE = {
  update: false,
  link: false,
  delete: false,
  manageViews: false,
} as const;

/**
 * The BARE context-summary document, for a test that needs to state `ancestry` or
 * `actions`. Enveloping is the caller's job here — deliberately, so the transport
 * boundary stays the one place the `{data, meta}` wrapper is applied.
 *
 * `actions` defaults to {@link SERVER_ACTIONS_NONE}, a shape a live response can
 * actually have.
 */
export function summaryDoc(overrides: Partial<ContextSummary> = {}): ContextSummary {
  return {
    entityId: ENTITY_ID,
    entityType: 'person',
    view: { entityType: 'person', scope: 'tenant', version: 3, rung: 'tenant' },
    counts: { relationships: [], assets: { total: 0, byType: [] } },
    ancestry: [],
    actions: { ...SERVER_ACTIONS_NONE },
    ...overrides,
  } as ContextSummary;
}

/**
 * One entry of `summary.actionSlots` — the SERVER-EVALUATED action set.
 *
 * A slot's presence IS the permission to offer it: the server has already intersected
 * platform authorization, the author's visibility rules, and workflow existence. So a test
 * that wants an action rendered puts a slot HERE, and one that wants it withheld leaves the
 * array empty or omits it. Nothing renders from `body.actions` any more.
 *
 * `summaryDoc` deliberately does NOT default `actionSlots` to `[]`: an ABSENT key is the
 * shape a pre-5.3 deployment sends, and every default-fixture row is therefore also a
 * fail-closed row for the absent case.
 */
export function actionSlot(
  overrides: Partial<ContextSummaryActionSlot> = {}
): ContextSummaryActionSlot {
  return {
    slotId: `${overrides.placement ?? 'header'}:0`,
    placement: 'header',
    actionType: 'workflow-trigger',
    workflowId: 'wf-a',
    ...overrides,
  };
}

/**
 * `GET entities/types` — the shared catalog the header's identity chip reads for a
 * type's LABEL, ICON and Presentation Block.
 *
 * A list envelope (`{data: {items, pagination}, meta}`), because `useEntityTypes`
 * reads `response.data.items`: the bare-array shape a fixture is tempting to write
 * is not what `paginated_response` returns.
 *
 * `presentation` defaults to `null` — the "type has no Block" case, which is the
 * one the type-name-identity fallback keys off. Pass a block explicitly to
 * exercise pre-binding.
 *
 * `sourceSchemaId` defaults to `null` — an UNGOVERNED type, which is the case the
 * key-art chip's "nowhere to write" state keys off. The
 * wire carries this field (`EntityTypeResponse.source_schema_id`); a row that needs
 * a governed type states it.
 */
export function entityTypes(
  items: Array<{
    id: string;
    displayName?: string;
    pluralDisplayName?: string;
    icon?: string;
    origin?: string;
    sourceSchemaId?: string | null;
    presentation?: Record<string, string | null> | null;
  }> = [{ id: 'person', displayName: 'Person', pluralDisplayName: 'People', icon: 'user' }]
) {
  return envelope({
    items: items.map((item) => ({
      pluralDisplayName: item.displayName ?? item.id,
      icon: 'user',
      origin: 'system',
      sourceSchemaId: null,
      presentation: null,
      ...item,
    })),
    pagination: { nextCursor: null, hasMore: false, pageSize: items.length },
  });
}

/** A resolved tenant view wrapping the given body. */
export function resolved(body: ViewDefinitionBody): ResolvedView {
  return { entityType: 'person', scope: 'tenant', version: 3, rung: 'tenant', body };
}

/** A definition body with the boilerplate filled in. */
export function body(overrides: Partial<ViewDefinitionBody>): ViewDefinitionBody {
  return { schemaVersion: '1', entityTypeId: 'person', ...overrides };
}

// A driveable IntersectionObserver

/**
 * `test/setup.ts` installs an `IntersectionObserver` whose `observe()` is a no-op
 * that NEVER invokes the callback, so `inView` can never flip and the scrollspy can
 * never fire under jsdom. That is correct for the rest of the suite and useless
 * here, so these suites install this local replacement, which captures every
 * observer and lets a test drive the callback by hand.
 */
/**
 * Spelled structurally rather than as `IntersectionObserverCallback` /
 * `IntersectionObserverInit`: those are TypeScript type-only names with no runtime
 * binding, so they are not in the browser globals this file is linted against and
 * `no-undef` reports them. (`IntersectionObserver` and `IntersectionObserverEntry`
 * ARE real constructors, so those names are fine.)
 */
type ObserverCallback = (
  entries: IntersectionObserverEntry[],
  observer: IntersectionObserver
) => void;

interface ObserverOptions {
  root?: Element | Document | null;
  rootMargin?: string;
  threshold?: number | number[];
}

export class DriveableObserver {
  static instances: DriveableObserver[] = [];

  readonly targets = new Set<Element>();

  constructor(
    readonly callback: ObserverCallback,
    readonly options?: ObserverOptions
  ) {
    DriveableObserver.instances.push(this);
  }

  observe(target: Element): void {
    this.targets.add(target);
  }

  unobserve(target: Element): void {
    this.targets.delete(target);
  }

  disconnect(): void {
    this.targets.clear();
  }

  takeRecords(): IntersectionObserverEntry[] {
    return [];
  }
}

/** Install the driveable observer. Call from `beforeEach`. */
export function installDriveableObserver(): void {
  DriveableObserver.instances = [];
  (globalThis as unknown as { IntersectionObserver: unknown }).IntersectionObserver =
    DriveableObserver;
}

/** Every live observer currently watching `target`. */
export function observersFor(target: Element): DriveableObserver[] {
  return DriveableObserver.instances.filter((observer) => observer.targets.has(target));
}

function entryFor(target: Element, isIntersecting: boolean, top: number) {
  return {
    target,
    isIntersecting,
    intersectionRatio: isIntersecting ? 1 : 0,
    boundingClientRect: { top } as DOMRectReadOnly,
    intersectionRect: {} as DOMRectReadOnly,
    rootBounds: null,
    time: 0,
  } as unknown as IntersectionObserverEntry;
}

/**
 * Fire an intersection for `target` on every observer watching it.
 *
 * ONE entry per callback. That is the right driver for the lazy-load gate (one
 * observer, one target) but it cannot exercise any logic that *compares* entries —
 * use {@link intersectMany} for that.
 *
 * @param top - the entry's `boundingClientRect.top`, which is how the scrollspy
 *   picks the topmost intersecting anchor.
 */
export function intersect(target: Element, isIntersecting = true, top = 0): void {
  for (const observer of observersFor(target)) {
    act(() => {
      observer.callback(
        [entryFor(target, isIntersecting, top)],
        observer as unknown as IntersectionObserver
      );
    });
  }
}

/**
 * Fire ONE batched callback carrying several intersecting entries.
 *
 * The real `IntersectionObserver` routinely delivers a batch: a scroll that crosses
 * two band anchors inside one frame is the normal case, not a corner. `intersect()`
 * delivers a single entry per call, which means the scrollspy's "pick the topmost"
 * reduce runs over an array of one and its comparison never decides anything — a
 * one-character inversion of that comparison left the whole rendering suite green.
 *
 * Each observer receives only the entries for targets it is actually watching, and
 * receives them in the order given, so a test can prove the answer does not depend
 * on input order.
 *
 * @param entries - `[element, boundingClientRect.top]` pairs.
 */
export function intersectMany(entries: ReadonlyArray<readonly [Element, number]>): void {
  const observers = new Set<DriveableObserver>();
  for (const [target] of entries) {
    for (const observer of observersFor(target)) observers.add(observer);
  }

  for (const observer of observers) {
    const batch = entries
      .filter(([target]) => observer.targets.has(target))
      .map(([target, top]) => entryFor(target, true, top));
    if (batch.length === 0) continue;
    act(() => {
      observer.callback(batch, observer as unknown as IntersectionObserver);
    });
  }
}

/** Force `matchMedia` to report a preference for reduced motion. */
export function setReducedMotion(matches: boolean): void {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    configurable: true,
    value: (query: string) => ({
      matches: query.includes('prefers-reduced-motion') ? matches : false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }),
  });
}

/**
 * A REAL {@link ApiError} for a given status — not a plain `Error` with a `status` field.
 *
 * `launchRefusalKey` classifies through `ApiError.isApiError(error)`, which checks the
 * prototype. A duck-typed object satisfies TypeScript and fails that guard at runtime, so
 * every refusal row would collapse to the generic `FAILED` sentence and the three named
 * refusals would look correct while being unreachable — a false green in exactly the place
 * the story adds distinctions.
 *
 * `response.status` (not `response.error.status`) is where the constructor reads it from.
 */
export function apiError(status: number, code = 'FORBIDDEN'): ApiError {
  return new ApiError({
    status,
    error: {
      code,
      message: `stubbed ${status}`,
      correlationId: 'test',
      timestamp: '2026-08-15T00:00:00Z',
    },
  } as never);
}
