/**
 * EntityViewRoute — the renderer engine's behaviour.
 *
 * Real QueryClient, real hooks, real `ViewSection` + registry; only the HTTP
 * layer (`api` from `@/shared/api`) and the legacy screen are stubbed. That keeps
 * the assertions about what the ENGINE does, not about what a mock returns.
 *
 * Covered here: the fallback rung → Generic Fallback View, the unresolvable
 * entity type, the missing-component degraded state, a throwing section not
 * taking the page, the one-shot version-mismatch refetch, duplicate section ids,
 * the empty content region, and that a republished definition changes the page
 * with no code change. Parallelism lives in `EntityViewRoute.parallel.test.tsx`.
 *
 * **Every resolve fixture is ENVELOPED.** `json_response` in the shared-utilities
 * layer always wraps as `{data, meta}`, and the backend's own test asserts
 * `_body(response)["data"]["rung"]`, so a bare fixture would pin a wire contract
 * that does not exist — and would make the renderer's unwrap untestable.
 */

import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactElement } from 'react';

const mockGet = vi.fn();

const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));

vi.mock('@/utils/logger', () => ({ logger: mockLogger }));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: (url: string) => mockGet(url) } };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

vi.mock('@/i18n/i18n', () => ({
  default: { t: (key: string) => key },
}));

vi.mock('../../components/LegacyEntityDetail', () => ({
  LegacyEntityDetail: ({ entityId }: { entityId: string }) => (
    <div data-testid="legacy-fallback">{entityId}</div>
  ),
}));

import { EntityViewRoute } from '../EntityViewRoute';
import { COMPONENT_REGISTRY } from '../registry';
import type { ResolvedView } from '../types';

// Fixtures

const ENTITY_ID = 'ent-1';

const ENTITY_PAYLOAD = {
  data: { entityId: ENTITY_ID, entityTypeId: 'person', name: 'Ada Lovelace' },
};

/**
 * The response envelope `json_response` always writes. Applied at the transport
 * boundary so the fixtures below stay readable as `ResolvedView` documents while
 * the mock returns exactly what the wire returns.
 */
function envelope<T>(payload: T) {
  return { data: payload, meta: { requestId: 'req-test', timestamp: '2024-01-01T00:00:00Z' } };
}

/** A promise this test settles by hand, to inspect a mid-flight render. */
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

/**
 * A context summary whose view echo is stated in full.
 *
 * Spelled out rather than defaulted with `??`: an explicit `scope: null` /
 * `version: null` IS the fallback echo, and `??` would silently replace it with
 * the tenant default — the fixture would then stop exercising the case its name
 * claims.
 */
function summary(
  echo: { scope: string | null; version: number | null; rung: string } = {
    scope: 'tenant',
    version: 3,
    rung: 'tenant',
  },
  entityType: string | null = 'person'
) {
  return envelope({
    entityId: ENTITY_ID,
    entityType,
    view: { entityType, ...echo },
    counts: { relationships: [], assets: { total: 0, byType: [] } },
    ancestry: [],
    actions: {},
  });
}

function resolved(overrides: Partial<ResolvedView> = {}): ResolvedView {
  return {
    entityType: 'person',
    scope: 'tenant',
    version: 3,
    rung: 'tenant',
    body: {
      schemaVersion: '1',
      entityTypeId: 'person',
      sections: [
        { id: 'sec-meta', component: 'metadata-table', label: 'Details' },
        { id: 'sec-rel', component: 'relationship-list', label: 'Appears in' },
      ],
    },
    ...overrides,
  };
}

/**
 * Route every page-open URL to a canned response.
 *
 * `resolve` handlers return the bare `ResolvedView` document; this wraps it in the
 * `{data, meta}` envelope, so no individual fixture can forget to.
 */
function route(handlers: {
  resolve?: (url: string) => unknown;
  entity?: unknown;
  summary?: unknown;
}) {
  mockGet.mockImplementation((url: string) => {
    if (url.startsWith('entity-views/resolve')) {
      return Promise.resolve(envelope(handlers.resolve?.(url) ?? resolved()));
    }
    if (url.endsWith('/context-summary')) {
      return Promise.resolve(handlers.summary ?? summary());
    }
    // The two catalogs the default page reads for its headings.
    if (url === 'entities/relationship-types' || url === 'entities/types') {
      return Promise.resolve({ data: { items: [] } });
    }
    return Promise.resolve(handlers.entity ?? ENTITY_PAYLOAD);
  });
}

/** The fallback rung's answer: no designed view for the type. */
const FALLBACK_RESOLUTION = {
  entityType: 'person',
  scope: null,
  version: null,
  rung: 'fallback',
  body: null,
} as const;

/** A fallback-echo summary whose entity holds links, so the default page has sections. */
function summaryWithLinks() {
  const base = summary({ scope: null, version: null, rung: 'fallback' });
  return {
    ...base,
    data: {
      ...base.data,
      counts: {
        relationships: [
          { relationshipType: 'has-key-entity', direction: 'incoming', count: 8 },
          { relationshipType: 'affiliated-with', direction: 'outgoing', count: 2 },
          { relationshipType: 'mentions', direction: 'incoming', count: 0 },
        ],
        assets: { total: 0, byType: [] },
      },
    },
  };
}

function renderRoute(ui: ReactElement = <EntityViewRoute entityId={ENTITY_ID} />) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  return {
    client,
    ...render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>),
  };
}

const resolveCalls = () => mockGet.mock.calls.filter(([url]) => url.startsWith('entity-views/'));

beforeEach(() => {
  vi.clearAllMocks();
});

describe('EntityViewRoute — resolution ladder', () => {
  it('renders the neutral shell while resolution is in flight (no legacy flash)', () => {
    route({});
    renderRoute();
    expect(screen.getByTestId('entity-view-shell')).toBeInTheDocument();
    expect(screen.queryByTestId('legacy-fallback')).not.toBeInTheDocument();
  });

  it('renders the resolved definition through the registry, in definition order', async () => {
    route({});
    renderRoute();
    await waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());

    const sections = screen.getAllByTestId(/^view-section-/);
    expect(sections.map((el) => el.getAttribute('data-testid'))).toEqual([
      'view-section-sec-meta',
      'view-section-sec-rel',
    ]);
    expect(sections[0]).toHaveAttribute('data-section-component', 'metadata-table');
    // NEITHER of these two is a stub any more — `metadata-table` and
    // `relationship-list` are real components — so each renders its own
    // honest unbound state instead: this definition binds no `bindings.namespace`
    // and no `relationshipProfile`, and both components' whole subject is the thing
    // that is missing. That the frames rendered at all is what this row is about.
    expect(screen.queryByTestId('section-stub')).not.toBeInTheDocument();
    expect(screen.getByTestId('metadata-unbound-sec-meta')).toBeInTheDocument();
    expect(screen.getByTestId('relationship-unbound-sec-rel')).toBeInTheDocument();
  });

  it('omits sections marked visible:false', async () => {
    route({
      resolve: () =>
        resolved({
          body: {
            schemaVersion: '1',
            entityTypeId: 'person',
            sections: [
              { id: 'shown', component: 'metadata-table' },
              { id: 'hidden', component: 'timeline', visible: false },
            ],
          },
        }),
    });
    renderRoute();
    await waitFor(() => expect(screen.getByTestId('view-section-shown')).toBeInTheDocument());
    expect(screen.queryByTestId('view-section-hidden')).not.toBeInTheDocument();
  });

  /** The legacy screen IS the Generic Fallback View. */
  it('draws the generated default page through the shell on the fallback rung', async () => {
    route({ resolve: () => FALLBACK_RESOLUTION, summary: summaryWithLinks() });
    renderRoute();
    await waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());
    // The same shell as a designed page, not the second screen.
    expect(screen.queryByTestId('legacy-fallback')).not.toBeInTheDocument();
    // One section per relationship group that HAS links, largest first; the group with
    // no links gets none.
    expect(
      screen.getByTestId('view-section-default-rel-has-key-entity-incoming')
    ).toBeInTheDocument();
    expect(
      screen.getByTestId('view-section-default-rel-affiliated-with-outgoing')
    ).toBeInTheDocument();
    expect(screen.queryByTestId('view-section-default-rel-mentions-incoming')).toBeNull();
  });

  it('draws the default page when the body is null even on a non-fallback rung', async () => {
    route({ resolve: () => resolved({ body: null }), summary: summaryWithLinks() });
    renderRoute();
    await waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());
    expect(screen.queryByTestId('legacy-fallback')).not.toBeInTheDocument();
  });

  it('draws the default page when resolution errors outright', async () => {
    mockGet.mockImplementation((url: string) => {
      if (url.startsWith('entity-views/resolve')) return Promise.reject(new Error('boom'));
      if (url.endsWith('/context-summary')) return Promise.resolve(summaryWithLinks());
      if (url === 'entities/relationship-types' || url === 'entities/types') {
        return Promise.resolve({ data: { items: [] } });
      }
      return Promise.resolve(ENTITY_PAYLOAD);
    });
    renderRoute();
    await waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());
    expect(screen.queryByTestId('legacy-fallback')).not.toBeInTheDocument();
  });

  it('waits for the summary before drawing the default page, so sections do not pop in', async () => {
    const pending = deferred<unknown>();
    mockGet.mockImplementation((url: string) => {
      if (url.startsWith('entity-views/resolve')) {
        return Promise.resolve(envelope(FALLBACK_RESOLUTION));
      }
      if (url.endsWith('/context-summary')) return pending.promise;
      if (url === 'entities/relationship-types' || url === 'entities/types') {
        return Promise.resolve({ data: { items: [] } });
      }
      return Promise.resolve(ENTITY_PAYLOAD);
    });
    renderRoute();
    // Resolution has answered "no designed view", but what the default is generated
    // from has not: the neutral shell holds.
    await waitFor(() => expect(resolveCalls()).toHaveLength(1));
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(screen.getByTestId('entity-view-shell')).toBeInTheDocument();
    expect(screen.queryByTestId('entity-view-renderer')).not.toBeInTheDocument();

    pending.resolve(summaryWithLinks());
    await waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());
  });

  it('keeps the retained screen as the floor when the entity itself did not load', async () => {
    mockGet.mockImplementation((url: string) => {
      if (url.startsWith('entity-views/resolve')) {
        return Promise.resolve(envelope(FALLBACK_RESOLUTION));
      }
      // The summary still names the type, so resolution runs; the entity read fails.
      if (url.endsWith('/context-summary')) return Promise.resolve(summaryWithLinks());
      if (url === 'entities/relationship-types' || url === 'entities/types') {
        return Promise.resolve({ data: { items: [] } });
      }
      return Promise.reject(new Error('not found'));
    });
    renderRoute();
    // That screen owns the not-found state; a generated page about nothing would not.
    await waitFor(() => expect(screen.getByTestId('legacy-fallback')).toBeInTheDocument());
    expect(screen.queryByTestId('entity-view-renderer')).not.toBeInTheDocument();
  });

  /**
   * The wire contract, asserted directly rather than only implied by the fixtures.
   * An unwrapped read would put `{data, meta}` in `resolved`, so `rung` would be
   * `undefined` — which is neither `'fallback'` nor a renderable definition, and
   * `body === null` would be false. The page would render nothing at all, and the
   * fallback ladder's bottom rung would never trigger.
   */
  it('reads the resolved definition out of the {data, meta} envelope', async () => {
    route({});
    renderRoute();
    await waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());
    // Sections came from `data.body.sections`, not from a bare top-level body.
    expect(screen.getByTestId('view-section-sec-meta')).toBeInTheDocument();
    // The rung reached telemetry, which only happens once `data` was unwrapped.
    const rungCall = mockLogger.info.mock.calls.find(([msg]) =>
      String(msg).includes('resolution rung')
    );
    expect(rungCall?.[1]).toMatchObject({ rung: 'tenant', version: 3 });
  });
});

/**
 * The entity type cannot be learned. Resolution is `enabled: false` in that state,
 * and a disabled React Query v5 query stays `status: 'pending'` forever — so the
 * neutral shell would spin permanently. The flag-OFF route renders
 * `DETAIL.NOT_FOUND` for these same inputs, so the floor is the right degradation
 * (Decision 3) rather than an indefinite spinner.
 */
describe('EntityViewRoute — unresolvable entity type', () => {
  it('falls back to the legacy screen when both id-only reads fail', async () => {
    mockGet.mockImplementation((url: string) => {
      if (url.startsWith('entity-views/resolve')) {
        throw new Error('resolve must not be issued without a type');
      }
      return Promise.reject(new Error('404'));
    });
    renderRoute();

    await waitFor(() => expect(screen.getByTestId('legacy-fallback')).toBeInTheDocument());
    expect(screen.queryByTestId('entity-view-shell')).not.toBeInTheDocument();
    expect(resolveCalls()).toHaveLength(0);
  });

  it('falls back to the legacy screen when the entity carries no type slug', async () => {
    // `toEntity` maps an absent `entityTypeId` to `''` on purpose (an absent slug
    // stays absent), and the summary echo has no type either.
    mockGet.mockImplementation((url: string) => {
      if (url.startsWith('entity-views/resolve')) {
        throw new Error('resolve must not be issued without a type');
      }
      if (url.endsWith('/context-summary')) {
        return Promise.resolve(summary({ scope: null, version: null, rung: 'fallback' }, null));
      }
      return Promise.resolve({ data: { entityId: ENTITY_ID, name: 'Untyped' } });
    });
    renderRoute();

    await waitFor(() => expect(screen.getByTestId('legacy-fallback')).toBeInTheDocument());
    expect(resolveCalls()).toHaveLength(0);
  });

  it('shows the shell (not the floor) while the id-only reads are still in flight', async () => {
    const entity = deferred<unknown>();
    const contextSummary = deferred<unknown>();
    mockGet.mockImplementation((url: string) => {
      if (url.startsWith('entity-views/resolve')) return Promise.resolve(envelope(resolved()));
      if (url.endsWith('/context-summary')) return contextSummary.promise;
      return entity.promise;
    });
    renderRoute();

    // Type unknown but still discoverable — degrading here would be the flash the
    // shell exists to prevent.
    expect(screen.getByTestId('entity-view-shell')).toBeInTheDocument();
    expect(screen.queryByTestId('legacy-fallback')).not.toBeInTheDocument();

    // And it was a wait, not a stall: the type lands and the page renders.
    entity.resolve(ENTITY_PAYLOAD);
    contextSummary.resolve(summary());
    await waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());
  });
});

describe('EntityViewRoute — placement pass-through', () => {
  const original = COMPONENT_REGISTRY['metadata-table'];
  const received: unknown[] = [];

  beforeEach(() => {
    received.length = 0;
    COMPONENT_REGISTRY['metadata-table'] = ({ section }) => {
      received.push(section);
      return <div data-testid="probe" />;
    };
  });

  afterEach(() => {
    COMPONENT_REGISTRY['metadata-table'] = original;
  });

  /**
   * Layout is the layout module's job. The engine must neither interpret `placement` nor
   * drop it, so the section reaches its component byte-identical.
   */
  it('hands the section to its component with placement/style/bindings untouched', async () => {
    const section = {
      id: 'sec-placed',
      component: 'metadata-table',
      label: 'Details',
      placement: { group: 'facts', zone: 'b' as const, span: 2 as const },
      style: { density: 'compact' as const, span: 2 as const },
      bindings: { fields: ['name', 'born'] },
    };
    route({
      resolve: () =>
        resolved({
          body: {
            schemaVersion: '1',
            entityTypeId: 'person',
            groups: [{ id: 'facts', label: 'Facts', chipLabel: 'Facts' }],
            sections: [section],
          },
        }),
    });
    renderRoute();

    await waitFor(() => expect(screen.getByTestId('probe')).toBeInTheDocument());
    expect(received[0]).toEqual(section);
  });
});

describe('EntityViewRoute — missing component', () => {
  it('renders the designed degraded state and keeps its siblings and the page', async () => {
    route({
      resolve: () =>
        resolved({
          body: {
            schemaVersion: '1',
            entityTypeId: 'person',
            sections: [
              { id: 'bogus', component: 'crystal-ball', label: 'From the future' },
              { id: 'ok', component: 'metadata-table', label: 'Details' },
            ],
          },
        }),
    });
    renderRoute();
    await waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());

    // Never blank, never an error that takes the page.
    expect(screen.getByTestId('section-unavailable')).toBeInTheDocument();
    expect(screen.getByText(/SECTION_UNAVAILABLE_DESC:crystal-ball/)).toBeInTheDocument();
    // The sibling and the page survive. `metadata-table` is a real
    // component, so the surviving sibling renders its own content rather than a stub.
    expect(screen.getByTestId('view-section-ok')).toBeInTheDocument();
    expect(screen.getByTestId('metadata-unbound-ok')).toBeInTheDocument();
  });
});

/**
 * Section `id` is the stable addressing handle but nothing enforces
 * uniqueness — not the JSON Schema, not `definition_gate.py` — so the
 * API accepts a definition with two sections sharing an id. Rendering both means a
 * React duplicate-key warning and two elements answering one `data-testid`.
 */
describe('EntityViewRoute — duplicate section ids', () => {
  it('renders the first occurrence only, and logs the collision', async () => {
    route({
      resolve: () =>
        resolved({
          body: {
            schemaVersion: '1',
            entityTypeId: 'person',
            sections: [
              { id: 'dupe', component: 'metadata-table', label: 'First' },
              { id: 'dupe', component: 'timeline', label: 'Second' },
              { id: 'unique', component: 'help-block', label: 'Help' },
            ],
          },
        }),
    });
    renderRoute();
    await waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());

    // One element per id, and it is the first occurrence that survived.
    expect(screen.getAllByTestId('view-section-dupe')).toHaveLength(1);
    expect(screen.getByTestId('view-section-dupe')).toHaveAttribute(
      'data-section-component',
      'metadata-table'
    );
    // The rest of the definition is unaffected.
    expect(screen.getByTestId('view-section-unique')).toBeInTheDocument();

    const warning = mockLogger.warn.mock.calls.find(([msg]) =>
      String(msg).includes('duplicate section ids')
    );
    expect(warning).toBeDefined();
    expect(warning?.[1]).toMatchObject({ entityId: ENTITY_ID, duplicateIds: ['dupe'] });
  });
});

/**
 * "Never blank" is a page-level discipline, not just a per-section one. A
 * definition with no sections — or with every section hidden — is a real authoring
 * outcome, and an empty content region reads as a broken page.
 */
describe('EntityViewRoute — nothing to show', () => {
  it('renders the designed empty state for a definition with no sections', async () => {
    route({
      resolve: () =>
        resolved({ body: { schemaVersion: '1', entityTypeId: 'person', sections: [] } }),
    });
    renderRoute();

    await waitFor(() => expect(screen.getByTestId('entity-view-empty')).toBeInTheDocument());
    expect(screen.getByText('VIEW_RENDERER.NO_SECTIONS')).toBeInTheDocument();
    // Still the renderer, not the fallback — the view resolved, it is just empty.
    expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument();
    expect(screen.queryByTestId('legacy-fallback')).not.toBeInTheDocument();
  });

  it('renders the empty state when every section is visible:false', async () => {
    route({
      resolve: () =>
        resolved({
          body: {
            schemaVersion: '1',
            entityTypeId: 'person',
            sections: [
              { id: 'a', component: 'metadata-table', visible: false },
              { id: 'b', component: 'timeline', visible: false },
            ],
          },
        }),
    });
    renderRoute();

    await waitFor(() => expect(screen.getByTestId('entity-view-empty')).toBeInTheDocument());
    expect(screen.queryByTestId('view-section-a')).not.toBeInTheDocument();
  });
});

describe('EntityViewRoute — per-section error boundary', () => {
  const original = COMPONENT_REGISTRY['help-block'];

  function Exploding(): ReactElement {
    throw new Error('section exploded');
  }

  beforeEach(() => {
    COMPONENT_REGISTRY['help-block'] = Exploding;
  });

  afterEach(() => {
    COMPONENT_REGISTRY['help-block'] = original;
  });

  it('contains a throwing section: siblings still render and the page survives', async () => {
    // React logs the caught error; silence it so the run output stays readable.
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {});
    route({
      resolve: () =>
        resolved({
          body: {
            schemaVersion: '1',
            entityTypeId: 'person',
            sections: [
              { id: 'boom', component: 'help-block', label: 'Help' },
              { id: 'fine', component: 'metadata-table', label: 'Details' },
            ],
          },
        }),
    });
    renderRoute();

    await waitFor(() => expect(screen.getByTestId('view-section-fine')).toBeInTheDocument());
    // The failing section's frame is still there, showing the compact inline state.
    expect(screen.getByTestId('view-section-boom')).toBeInTheDocument();
    expect(screen.getByText(/ERRORS.UNABLE_TO_LOAD/)).toBeInTheDocument();
    // The page did not go down with it. The surviving sibling is a real
    // `metadata-table`, so it renders its own content.
    expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument();
    expect(screen.getByTestId('metadata-unbound-fine')).toBeInTheDocument();
    consoleError.mockRestore();
  });
});

describe('EntityViewRoute — version mismatch', () => {
  /**
   * The endpoint is version-LESS: `resolve_view.py` reads only `entityType` and
   * ignores unknown query params, so the fixture returns the SAME current
   * definition whatever `?version=` says. Modelling a version-aware endpoint here
   * would teach a reader the param selects a definition, which it does not. What
   * IS asserted is the reconciliation's call count and its distinct URL — the two
   * things the renderer actually controls.
   */
  it('refetches EXACTLY once, on a distinct URL, when the summary echo disagrees', async () => {
    // Resolve reports v3; the summary echo says v4 — a publish landed between.
    route({ summary: summary({ scope: 'tenant', version: 4, rung: 'tenant' }) });
    renderRoute();

    await waitFor(() => expect(resolveCalls()).toHaveLength(2));
    // The reconciliation request is a distinct URL, so it cannot be answered
    // from the browser-cache entry that produced the mismatch.
    expect(resolveCalls()[1][0]).toContain('version=4');

    // And it never loops: the guard disarms after the single retry, even though
    // the reconciled response still reports v3 and is re-compared on arrival.
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(resolveCalls()).toHaveLength(2);
  });

  /**
   * Arming the reconcile changes the query key, which is a brand-new query with
   * no data of its own. Without `placeholderData: keepPreviousData` the renderer
   * drops to `isPending` and swaps the rendered sections for the neutral shell
   * for the length of the refetch — a visible flash on a page that was correct.
   */
  it('holds the rendered definition through the reconciliation refetch (no shell flash)', async () => {
    const reconcile = deferred<unknown>();
    mockGet.mockImplementation((url: string) => {
      if (url.startsWith('entity-views/resolve')) {
        return url.includes('version=4')
          ? reconcile.promise
          : Promise.resolve(envelope(resolved()));
      }
      if (url.endsWith('/context-summary')) {
        return Promise.resolve(summary({ scope: 'tenant', version: 4, rung: 'tenant' }));
      }
      return Promise.resolve(ENTITY_PAYLOAD);
    });
    renderRoute();

    await waitFor(() => expect(screen.getByTestId('view-section-sec-meta')).toBeInTheDocument());
    await waitFor(() => expect(resolveCalls()).toHaveLength(2));

    // Mid-flight: the reconciliation has not answered, and the page is unchanged.
    expect(screen.getByTestId('view-section-sec-meta')).toBeInTheDocument();
    expect(screen.queryByTestId('entity-view-shell')).not.toBeInTheDocument();

    reconcile.resolve(envelope(resolved()));
    await waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());
    expect(screen.getByTestId('view-section-sec-meta')).toBeInTheDocument();
  });

  it('does not refetch when the echoed version matches', async () => {
    route({ summary: summary({ scope: 'tenant', version: 3, rung: 'tenant' }) });
    renderRoute();
    await waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(resolveCalls()).toHaveLength(1);
  });

  it('does not refetch when only the summary saw the fallback rung (no version to reconcile to)', async () => {
    // Resolve found a tenant view at v3; the summary echo saw the fallback. A
    // real disagreement, but "render the echoed version" has no target.
    route({ summary: summary({ scope: null, version: null, rung: 'fallback' }) });
    renderRoute();
    await waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());
    await new Promise((resolve) => setTimeout(resolve, 50));
    // Reported, but not reconcilable — one request, no loop.
    expect(resolveCalls()).toHaveLength(1);
  });

  it('does not treat a fallback-on-both-sides render as a mismatch', async () => {
    route({
      resolve: () => ({
        entityType: 'person',
        scope: null,
        version: null,
        rung: 'fallback',
        body: null,
      }),
      summary: summary({ scope: null, version: null, rung: 'fallback' }),
    });
    renderRoute();
    await waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(resolveCalls()).toHaveLength(1);
  });
});

describe('EntityViewRoute — publish changes the page with no deployment', () => {
  it('renders the new sections when the definition changes, with no code change', async () => {
    route({});
    const { client } = renderRoute();
    await waitFor(() => expect(screen.getByTestId('view-section-sec-meta')).toBeInTheDocument());

    // A publish lands: the SAME query now resolves a different definition.
    mockGet.mockImplementation((url: string) => {
      if (url.startsWith('entity-views/resolve')) {
        return Promise.resolve(
          envelope(
            resolved({
              version: 4,
              body: {
                schemaVersion: '1',
                entityTypeId: 'person',
                sections: [{ id: 'brand-new', component: 'asset-gallery', label: 'Gallery' }],
              },
            })
          )
        );
      }
      if (url.endsWith('/context-summary'))
        return Promise.resolve(summary({ scope: 'tenant', version: 4, rung: 'tenant' }));
      return Promise.resolve(ENTITY_PAYLOAD);
    });
    await client.refetchQueries({ queryKey: ['entity-views'] });

    await waitFor(() => expect(screen.getByTestId('view-section-brand-new')).toBeInTheDocument());
    expect(screen.queryByTestId('view-section-sec-meta')).not.toBeInTheDocument();
  });
});
