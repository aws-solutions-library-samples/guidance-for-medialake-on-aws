/**
 * The relationship sections, RENDERED.
 *
 * Integration rather than unit: `relationshipSectionModel.test.ts` already pins the
 * algebra, so what is worth asserting here is the DOM and the NETWORK it produces —
 * which direction the request carried, whether the count on screen precedes the
 * list, whether a row is a real anchor with a real `href`, and whether the three
 * non-list states are actually distinguishable.
 *
 * Real QueryClient, real hooks, real registry. Only the HTTP layer, the logger,
 * i18n and the router's `Link` are stubbed.
 *
 * Two harness properties the rows below depend on, so they are stated once:
 *
 * - **the router mock INTERPOLATES `params`**, so `href` is the real resolved path
 *   (`/metadata/entities/ent-2`) and not the route pattern. Asserting a pattern
 *   would pass for a link pointing at nothing;
 * - **the section fixture honours `pageSize`**, slicing its row list the way the
 *   server does. Without that, "the rendered row count equals the requested preview
 *   size" would be a property of the fixture rather than of the component.
 *
 * **Every fixture is ENVELOPED** (`{data, meta}`), because `json_response` always
 * wraps — a bare fixture would pin a wire contract that does not exist.
 */

import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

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

vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key, language: 'en' } }));

/**
 * The router's `Link`, with `params` INTERPOLATED into `to`.
 *
 * `to="/metadata/entities/$entityId"` + `params={{entityId: 'ent-2'}}` has to become
 * `href="/metadata/entities/ent-2"`, because the claim under test is that a row
 * navigates to the counterpart's resolved view — and a mock that rendered the raw
 * pattern would be satisfied by a link to `$entityId`, which goes nowhere.
 */
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    to,
    params,
    children,
    ...rest
  }: {
    to: string;
    params?: Record<string, string>;
    children: React.ReactNode;
  }) => (
    <a
      href={Object.entries(params ?? {}).reduce(
        (path, [key, value]) => path.replace(`$${key}`, String(value)),
        to
      )}
      {...rest}
    >
      {children}
    </a>
  ),
}));

vi.mock('../../components/LegacyEntityDetail', () => ({
  LegacyEntityDetail: ({ entityId }: { entityId: string }) => (
    <div data-testid="legacy-fallback">{entityId}</div>
  ),
}));

import { EntityViewRoute } from '../EntityViewRoute';
import { resetRelationshipSectionWarnings } from '../relationships/relationshipSectionModel';
import {
  markRelationshipRemoved,
  resetRemovedRelationships,
} from '../relationships/removedRelationships';
import { recordLinkRemoval, resetRecentRemovals } from '../../api/recentlyRemoved';
import { SKELETON_GRIDS, sectionSkeletonItemsHeight } from '../sectionSkeletons';
import {
  ENTITY_ID,
  body,
  entityTypes,
  envelope,
  installDriveableObserver,
  resolved,
  summaryDoc,
} from './viewFixtures';
import type { ContextSummary } from '../../api';
import type { ViewDefinitionBody, ViewSectionDefinition, ViewTableColumn } from '../types';

// Fixtures

const CAST_TYPE = 'performedIn';

/** One relationship-section row, camelCase like the route emits it. */
function rowDoc(
  index: number,
  overrides: {
    title?: string | null;
    tombstone?: boolean;
    status?: string;
    metadata?: Record<string, unknown>;
    createdBy?: string | null;
    linkedBy?: { type: string; id: string; name: string; executionId: string } | null;
    createdAt?: string | null;
    entityId?: string;
    relationshipType?: string;
    thumbnail?: string | null;
    /** Extra keys for the counterpart block: its type, its `fields`, its asset edge. */
    counterpart?: Record<string, unknown>;
  } = {}
) {
  return {
    relationshipId: `rel-${index}`,
    relationshipType: overrides.relationshipType ?? CAST_TYPE,
    direction: 'incoming',
    counterpart: {
      // `ent-c{n}`, never `ent-{n}`: `ENTITY_ID` is `ent-1`, and a counterpart id
      // that collided with the PAGE entity's would let a row's `href` assertion
      // pass while pointing at the page you are already on.
      entityId: overrides.entityId ?? `ent-c${index}`,
      title: overrides.title === undefined ? `Person ${index}` : overrides.title,
      subtitle: null,
      thumbnail: overrides.thumbnail ?? null,
      entityTypeId: 'person',
      tombstone: overrides.tombstone ?? false,
      ...(overrides.status ? { status: overrides.status } : {}),
      ...(overrides.counterpart ?? {}),
    },
    metadata: overrides.metadata ?? {},
    createdAt: overrides.createdAt === undefined ? '2026-01-02T00:00:00Z' : overrides.createdAt,
    createdBy: overrides.createdBy === undefined ? 'user-1' : overrides.createdBy,
    ...(overrides.linkedBy !== undefined ? { linkedBy: overrides.linkedBy } : {}),
  };
}

/** `GET entities/relationship-types` — a list envelope, like `paginated_response`. */
function relationshipTypes(
  items: Array<{ id: string; sourceTypes?: string[]; targetTypes?: string[] }>
) {
  return envelope({
    items: items.map((item) => ({
      displayName: item.id,
      reverseLabel: '',
      sourceTypes: [],
      targetTypes: [],
      cardinality: 'many_to_many',
      allowCircular: false,
      origin: 'system',
      ...item,
    })),
    pagination: { nextCursor: null, hasMore: false, pageSize: items.length },
  });
}

/** Every relationship type a definition's sections bind, as unconstrained catalog rows. */
function boundTypesOf(definition: ViewDefinitionBody): Array<{ id: string }> {
  const ids = new Set<string>();
  for (const section of definition.sections ?? []) {
    const type = section.relationshipProfile?.relationshipType;
    if (type) ids.add(type);
    const via = section.relationshipProfile?.via?.relationshipType;
    if (via) ids.add(via);
  }
  return [...ids].map((id) => ({ id }));
}

interface SectionAnswer {
  /** The full row list. The fixture slices it by the REQUESTED pageSize. */
  rows: Array<ReturnType<typeof rowDoc> & { via?: Record<string, unknown> | null }>;
  /** `meta.summary.total` — the whole section, independent of the page. */
  total?: number;
}

interface RouteOptions {
  definition: ViewDefinitionBody;
  summary?: Partial<ContextSummary>;
  /** Per-direction section answers. A missing direction answers empty. */
  sections?: Partial<Record<'incoming' | 'outgoing', SectionAnswer>>;
  /** Replaces the section handler outright (deferred reads, errors). */
  sectionHandler?: (url: string) => Promise<unknown>;
  relationshipTypes?: ReturnType<typeof relationshipTypes>;
  entityTypeId?: string;
}

/** The `direction` / `pageSize` a recorded section URL carried. */
function paramsOf(url: string): URLSearchParams {
  return new URLSearchParams(url.slice(url.indexOf('?') + 1));
}

/**
 * A promise whose settling the test controls — the `EntityViewRoute.parallel`
 * helper, copied because "the count is on screen while the read is unsettled" is
 * only assertable against a read that is genuinely unsettled.
 */
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

/**
 * Flush every read that CAN settle, leaving the deliberately-held ones held.
 *
 * For asserting an ABSENCE at a specific moment. `waitFor` proves something arrives;
 * proving something does not arrive needs a point in time after which it would have,
 * and a few macrotask turns is that point once React Query's own scheduling has run.
 */
async function settleEverythingElse(turns = 3): Promise<void> {
  for (let turn = 0; turn < turns; turn += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

function route(options: RouteOptions) {
  mockGet.mockImplementation((url: string) => {
    if (url.startsWith('entity-views/resolve')) {
      return Promise.resolve(envelope(resolved(options.definition)));
    }
    if (url.endsWith('/context-summary')) {
      return Promise.resolve(
        envelope(
          summaryDoc({ entityType: options.entityTypeId ?? 'title', ...(options.summary ?? {}) })
        )
      );
    }
    if (url === 'entities/types') {
      return Promise.resolve(
        entityTypes([
          { id: options.entityTypeId ?? 'title', displayName: 'Title' },
          { id: 'person', displayName: 'Person' },
        ])
      );
    }
    if (url === 'entities/relationship-types') {
      // By default the catalog PUBLISHES every type the definition binds, with
      // unconstrained endpoints (direction still falls back to outgoing). A catalog that
      // was read and lacks a bound type now leaves that section out of the page, so a
      // fixture that meant "the direction cannot be derived" must not also mean "this
      // tenant never installed the contract".
      return Promise.resolve(
        options.relationshipTypes ?? relationshipTypes(boundTypesOf(options.definition))
      );
    }
    if (url.includes('/sections/relationships')) {
      if (options.sectionHandler) return options.sectionHandler(url);
      const params = paramsOf(url);
      const direction = params.get('direction') as 'incoming' | 'outgoing';
      const answer = options.sections?.[direction] ?? { rows: [] };
      // The server returns at most `pageSize` rows. Slicing here is what makes
      // "the rendered row count is the requested preview size" a claim about the
      // component rather than about this fixture.
      const pageSize = Number(params.get('pageSize') ?? '25');
      const page = answer.rows.slice(0, pageSize);
      return Promise.resolve({
        data: {
          items: page,
          pagination: { nextCursor: null, hasMore: page.length < answer.rows.length, pageSize },
        },
        meta: { summary: { total: answer.total ?? answer.rows.length } },
      });
    }
    if (url.startsWith('schemas/')) return Promise.resolve(envelope({}));
    if (url === 'entities' || url.startsWith('entities?')) {
      return Promise.resolve(
        envelope({ items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 0 } })
      );
    }
    return Promise.resolve(
      envelope({
        entityId: ENTITY_ID,
        entityTypeId: options.entityTypeId ?? 'title',
        name: 'Pilot',
        metadata: {},
      })
    );
  });
}

function renderRoute() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  return render(
    <QueryClientProvider client={client}>
      <EntityViewRoute entityId={ENTITY_ID} />
    </QueryClientProvider>
  );
}

const awaitRenderer = () =>
  waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());

/** Every relationship-section URL requested so far. */
const sectionUrls = (): string[] =>
  mockGet.mock.calls
    .map(([url]) => url as string)
    .filter((url) => url.includes('/sections/relationships'));

/** The pivot-navigation telemetry payloads emitted so far. */
const pivots = () =>
  mockLogger.info.mock.calls
    .filter(([message]) => String(message).includes('pivot navigation'))
    .map(([, payload]) => payload as Record<string, unknown>);

/** A one-section definition, so nothing needs the lazy observer driven. */
function oneSection(section: ViewSectionDefinition): ViewDefinitionBody {
  return body({ sections: [section] });
}

const castTable = (overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition => ({
  id: 'cast',
  component: 'relationship-table',
  label: 'Cast',
  relationshipProfile: { relationshipType: CAST_TYPE },
  ...overrides,
});

beforeEach(() => {
  vi.clearAllMocks();
  installDriveableObserver();
  resetRelationshipSectionWarnings();
});

// The three states, and they must not look alike

describe('unbound / designed-empty / error are three different states', () => {
  it('an unbound section says so and issues NO request', async () => {
    route({
      definition: oneSection({ id: 'cast', component: 'relationship-table', label: 'Cast' }),
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('relationship-unbound-cast')).toBeInTheDocument()
    );
    expect(screen.queryByTestId('relationship-empty-cast')).not.toBeInTheDocument();
    expect(screen.queryByTestId('section-error')).not.toBeInTheDocument();
    // Nothing to ask for: the route requires `relationshipType`, so a request here
    // would be a guaranteed 400.
    expect(sectionUrls()).toEqual([]);
  });

  it('a configured section with zero rows renders the DESIGNED empty state', async () => {
    route({ definition: oneSection(castTable()), sections: { outgoing: { rows: [], total: 0 } } });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('relationship-empty-cast')).toBeInTheDocument());
    expect(screen.queryByTestId('relationship-unbound-cast')).not.toBeInTheDocument();
    expect(screen.queryByTestId('section-error')).not.toBeInTheDocument();
    // A configured section DID ask — which is what distinguishes this from unbound.
    expect(sectionUrls()).toHaveLength(1);
  });

  /*
    The fourth state, and the one that is not drawn at all: the tenant's catalog was read
    and does not publish the bound type (a platform page binding a package's contract on a
    tenant that never installed the package). An empty list here would offer a link the
    Entity Service refuses, so the section is left out — and reads nothing.
  */
  it('a section bound to a type the tenant does not publish is left out and reads nothing', async () => {
    route({
      definition: body({
        sections: [{ id: 'details', component: 'metadata-table', label: 'Details' }, castTable()],
      }),
      relationshipTypes: relationshipTypes([{ id: 'somethingElse' }]),
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(mockGet.mock.calls.map(([url]) => url)).toContain('entities/relationship-types')
    );
    await settleEverythingElse();
    expect(screen.getByTestId('view-section-details')).toBeInTheDocument();
    expect(screen.queryByTestId('view-section-cast')).not.toBeInTheDocument();
    expect(sectionUrls()).toEqual([]);
  });

  it('a failed catalog read keeps the section rather than guessing it away', async () => {
    mockGet.mockImplementation((url: string) => {
      if (url === 'entities/relationship-types') return Promise.reject(new Error('catalog down'));
      if (url.startsWith('entity-views/resolve')) {
        return Promise.resolve(envelope(resolved(oneSection(castTable()))));
      }
      if (url.endsWith('/context-summary')) {
        return Promise.resolve(envelope(summaryDoc({ entityType: 'title' })));
      }
      if (url.includes('/sections/relationships')) {
        return Promise.resolve({
          data: { items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 6 } },
          meta: { summary: { total: 0 } },
        });
      }
      if (url === 'entities/types') return Promise.resolve(entityTypes([{ id: 'title' }]));
      return Promise.resolve(
        envelope({ entityId: ENTITY_ID, entityTypeId: 'title', metadata: {} })
      );
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('view-section-cast')).toBeInTheDocument());
  });

  it('a failed read renders the section error state with a working retry', async () => {
    let attempt = 0;
    route({
      definition: oneSection(castTable()),
      sectionHandler: () => {
        attempt += 1;
        return attempt === 1
          ? Promise.reject(new Error('boom'))
          : Promise.resolve({
              data: {
                items: [rowDoc(1)],
                pagination: { nextCursor: null, hasMore: false, pageSize: 6 },
              },
              meta: { summary: { total: 1 } },
            });
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('section-error')).toBeInTheDocument());
    expect(screen.queryByTestId('relationship-empty-cast')).not.toBeInTheDocument();
    expect(screen.queryByTestId('relationship-unbound-cast')).not.toBeInTheDocument();
    // The frame survives — a degraded SECTION, never a broken page.
    expect(screen.getByTestId('view-section-cast')).toBeInTheDocument();

    await userEvent.click(screen.getByText('common:ACTIONS.RETRY'));
    await waitFor(() => expect(screen.getByTestId('relationship-row-rel-1')).toBeInTheDocument());
  });
});

describe('the designed empty state CTA is capability-gated', () => {
  const emptyCast = { definition: oneSection(castTable()), sections: { outgoing: { rows: [] } } };

  it('renders when the caller may link', async () => {
    route({ ...emptyCast, summary: { actions: { link: true } } });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('relationship-empty-cta-cast')).toBeInTheDocument()
    );
  });

  it('is absent when the server evaluated the action as false', async () => {
    route({ ...emptyCast, summary: { actions: { link: false } } });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('relationship-empty-cast')).toBeInTheDocument());
    expect(screen.queryByTestId('relationship-empty-cta-cast')).not.toBeInTheDocument();
  });

  /**
   * Fail-closed. An absent key means the affordance was NOT EVALUATED, which is a
   * different state from `false` and must produce the same answer: no CTA. Asserted
   * on the empty state itself so the element the CTA would live in is present.
   */
  it('is absent when the action key was never evaluated', async () => {
    route({ ...emptyCast, summary: { actions: {} } });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('relationship-empty-cast')).toBeInTheDocument());
    expect(screen.queryByTestId('relationship-empty-cta-cast')).not.toBeInTheDocument();
  });

  /** A CTA that opens nothing would be a dead button, so the surface is asserted. */
  it('opens the ONE page-level link dialog', async () => {
    route({ ...emptyCast, summary: { actions: { link: true } } });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('relationship-empty-cta-cast')).toBeInTheDocument()
    );
    expect(screen.queryByText('LINK.TITLE')).not.toBeInTheDocument();
    await userEvent.click(screen.getByTestId('relationship-empty-cta-cast'));
    await waitFor(() => expect(screen.getByText('LINK.TITLE')).toBeInTheDocument());
  });

  /**
   * The direction gate, both branches, on the same permission.
   *
   * `resolveDirection` answers `incoming` iff the page type is in `targetTypes` and
   * NOT in `sourceTypes`. `LinkRelationshipDialog` offers types where
   * `sourceTypes.length === 0 || sourceTypes.includes(pageType)`. Those are
   * complements — so on every incoming section the dialog's picker cannot select the
   * section's own relationship type, and the button could not complete its task.
   * `link: true` in both rows, so the ONLY thing that differs is the derived half.
   */
  it('renders the CTA on an empty OUTGOING section', async () => {
    route({
      definition: oneSection(castTable()),
      entityTypeId: 'person',
      relationshipTypes: relationshipTypes([
        { id: CAST_TYPE, sourceTypes: ['person'], targetTypes: ['title'] },
      ]),
      summary: { entityType: 'person', actions: { link: true } },
      sections: { outgoing: { rows: [], total: 0 } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('relationship-empty-cast')).toBeInTheDocument());
    expect(screen.getByTestId('relationship-empty-cta-cast')).toBeInTheDocument();
  });

  it('suppresses the CTA on an empty INCOMING section with the same link permission', async () => {
    route({
      definition: oneSection(castTable()),
      entityTypeId: 'title',
      relationshipTypes: relationshipTypes([
        { id: CAST_TYPE, sourceTypes: ['person'], targetTypes: ['title'] },
      ]),
      summary: { entityType: 'title', actions: { link: true } },
      sections: { incoming: { rows: [], total: 0 } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('relationship-empty-cast')).toBeInTheDocument());
    // The half is what differs from the row above, and it is what removes the button.
    expect(paramsOf(sectionUrls()[0]).get('direction')).toBe('incoming');
    expect(screen.queryByTestId('relationship-empty-cta-cast')).not.toBeInTheDocument();
  });

  /**
   * With the catalog already a dependency of the direction, naming the kinds
   * that would appear here costs nothing. `performedIn` read `incoming` on a Title,
   * so the counterpart endpoint is `sourceTypes` — Person.
   */
  it('names the counterpart kinds in the empty copy when the catalog has them', async () => {
    route({
      definition: oneSection(castTable()),
      entityTypeId: 'title',
      relationshipTypes: relationshipTypes([
        { id: CAST_TYPE, sourceTypes: ['person'], targetTypes: ['title'] },
      ]),
      sections: { incoming: { rows: [], total: 0 } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('relationship-empty-desc-cast')).toHaveTextContent(
        'VIEW_RENDERER.RELATIONSHIP_EMPTY_DESC_TYPES'
      )
    );
    // The resolved type LABEL, not the slug — `entities/types` says "Person".
    expect(screen.getByTestId('relationship-empty-desc-cast')).toHaveTextContent('Person');
  });

  it('keeps the generic copy when the type has no constrained counterpart endpoint', async () => {
    route({
      definition: oneSection(castTable()),
      relationshipTypes: relationshipTypes([{ id: CAST_TYPE }]),
      sections: { outgoing: { rows: [], total: 0 } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('relationship-empty-desc-cast')).toHaveTextContent(
        'VIEW_RENDERER.RELATIONSHIP_EMPTY_DESC'
      )
    );
    expect(screen.getByTestId('relationship-empty-desc-cast')).not.toHaveTextContent(
      'RELATIONSHIP_EMPTY_DESC_TYPES'
    );
  });
});

// Counts precede lists

describe('counts render before lists', () => {
  /**
   * The AC clause, asserted with the section read DEFERRED — which is the only
   * state in which "before" means anything. The count is summary-borne, the rows
   * are query-borne, so with the query unsettled the count must be on screen and
   * the rows must not.
   */
  it('renders the summary-borne count while the section query is still pending', async () => {
    const rows = deferred<unknown>();
    route({
      definition: oneSection(castTable()),
      summary: {
        counts: {
          relationships: [{ relationshipType: CAST_TYPE, direction: 'outgoing', count: 12 }],
          assets: { total: 0, byType: [] },
        },
      },
      sectionHandler: () => rows.promise,
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('relationship-count-cast')).toHaveTextContent('12')
    );
    // Nothing has been listed yet — the count did not wait for it. Asserted while
    // the read is UNSETTLED, which is the only state in which "before" is a claim.
    expect(sectionUrls()).toHaveLength(1);
    expect(screen.queryAllByTestId(/^relationship-table-row-/)).toHaveLength(0);

    rows.resolve({
      data: { items: [rowDoc(1)], pagination: { nextCursor: null, hasMore: false, pageSize: 6 } },
      meta: { summary: { total: 12 } },
    });
    await waitFor(() =>
      expect(screen.getByTestId('relationship-table-row-rel-1')).toBeInTheDocument()
    );
    // The count did not move when the rows arrived: it was never query-borne.
    expect(screen.getByTestId('relationship-count-cast')).toHaveTextContent('12');
  });

  it('renders a real zero rather than suppressing it', async () => {
    route({ definition: oneSection(castTable()), sections: { outgoing: { rows: [] } } });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('relationship-count-cast')).toHaveTextContent('0')
    );
  });
});

// The footer

describe('"N of M · View all ›"', () => {
  const rows = Array.from({ length: 12 }, (_, index) => rowDoc(index + 1));

  it('renders with N loaded of M total when the section overflows its preview', async () => {
    route({
      definition: oneSection(castTable({ relationshipProfile: { relationshipType: CAST_TYPE } })),
      sections: { outgoing: { rows, total: 40 } },
    });
    renderRoute();
    await awaitRenderer();

    // A table previews 6, so 6 rows are loaded out of a stated 40.
    await waitFor(() =>
      expect(screen.getByTestId('relationship-footer-count-cast')).toHaveTextContent('6,40')
    );
    expect(screen.getAllByTestId(/^relationship-table-row-/)).toHaveLength(6);
  });

  it('renders no footer when the whole section fits in the preview', async () => {
    route({
      definition: oneSection(castTable()),
      sections: { outgoing: { rows: rows.slice(0, 4), total: 4 } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getAllByTestId(/^relationship-table-row-/)).toHaveLength(4));
    expect(screen.queryByTestId('relationship-footer-cast')).not.toBeInTheDocument();
  });

  it('expanding re-reads at the profile pageSize, in the section', async () => {
    route({
      definition: oneSection(
        castTable({ relationshipProfile: { relationshipType: CAST_TYPE, pageSize: 10 } })
      ),
      sections: { outgoing: { rows, total: 40 } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('relationship-view-all-cast')).toBeInTheDocument()
    );
    expect(paramsOf(sectionUrls()[0]).get('pageSize')).toBe('6');

    await userEvent.click(screen.getByTestId('relationship-view-all-cast'));

    await waitFor(() => expect(sectionUrls()).toHaveLength(2));
    expect(paramsOf(sectionUrls()[1]).get('pageSize')).toBe('10');
    // More rows are actually on screen — the expand did something.
    await waitFor(() => expect(screen.getAllByTestId(/^relationship-table-row-/)).toHaveLength(10));
    expect(screen.getByTestId('relationship-footer-count-cast')).toHaveTextContent('10,40');
    // One expansion is all there is: there is no infinite-query hook for this
    // endpoint, so a second "View all" would be an offer nothing can honour.
    expect(screen.queryByTestId('relationship-view-all-cast')).not.toBeInTheDocument();
  });

  /**
   * The rows and the footer survive the expand, asserted WHILE the second read is
   * unsettled — which is the only window in which the claim exists.
   *
   * `pageSize` is part of the query key, so expanding creates a new query with no
   * data of its own: without a placeholder the rows went to `[]`, `total` to `0` and
   * `footer.show` to false, so the affordance the reader had just clicked deleted
   * itself with no skeleton and no spinner.
   */
  it('keeps the loaded rows and the footer on screen while the expand is in flight', async () => {
    const expanded = deferred<unknown>();
    let call = 0;
    route({
      definition: oneSection(
        castTable({ relationshipProfile: { relationshipType: CAST_TYPE, pageSize: 10 } })
      ),
      sectionHandler: (url) => {
        call += 1;
        if (call === 1) {
          return Promise.resolve({
            data: {
              items: rows.slice(0, 6),
              pagination: { nextCursor: null, hasMore: true, pageSize: 6 },
            },
            meta: { summary: { total: 40 } },
          });
        }
        // The second read — held open, so the section is observed mid-expand.
        void url;
        return expanded.promise;
      },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('relationship-view-all-cast')).toBeInTheDocument()
    );

    await userEvent.click(screen.getByTestId('relationship-view-all-cast'));
    await waitFor(() => expect(sectionUrls()).toHaveLength(2));

    // Mid-expand: the six rows are still there and so is the footer that produced
    // the click. Not the empty state, not a blank body. `queryAll` rather than
    // `getAll` so a blanked table fails on the COUNT rather than on an element lookup.
    expect(screen.queryAllByTestId(/^relationship-table-row-/)).toHaveLength(6);
    expect(screen.getByTestId('relationship-footer-cast')).toBeInTheDocument();
    expect(screen.getByTestId('relationship-footer-count-cast')).toHaveTextContent('6,40');
    expect(screen.queryByTestId('relationship-empty-cast')).not.toBeInTheDocument();

    expanded.resolve({
      data: {
        items: rows.slice(0, 10),
        pagination: { nextCursor: null, hasMore: true, pageSize: 10 },
      },
      meta: { summary: { total: 40 } },
    });
    await waitFor(() => expect(screen.getAllByTestId(/^relationship-table-row-/)).toHaveLength(10));
  });
});

// Sort, validated client-side

describe('sort validation', () => {
  it('passes a whitelisted field and its order through', async () => {
    route({
      definition: oneSection(
        castTable({
          relationshipProfile: {
            relationshipType: CAST_TYPE,
            sort: { field: 'title', direction: 'asc' },
          },
        })
      ),
      sections: { outgoing: { rows: [rowDoc(1)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(sectionUrls()).toHaveLength(1));
    expect(paramsOf(sectionUrls()[0]).get('sort')).toBe('title');
    expect(paramsOf(sectionUrls()[0]).get('order')).toBe('asc');
  });

  /**
   * An edge-field sort is a legal definition and a server 400. The section still
   * loads: the request carries NO sort, and the rows render.
   */
  it('drops an unsortable field and still loads the section', async () => {
    route({
      definition: oneSection(
        castTable({
          relationshipProfile: {
            relationshipType: CAST_TYPE,
            sort: { field: 'character', direction: 'asc' },
          },
        })
      ),
      sections: { outgoing: { rows: [rowDoc(1)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('relationship-row-rel-1')).toBeInTheDocument());
    expect(paramsOf(sectionUrls()[0]).has('sort')).toBe(false);
    expect(paramsOf(sectionUrls()[0]).has('order')).toBe(false);
    expect(
      mockLogger.warn.mock.calls.some(([, payload]) =>
        Boolean(payload && (payload as { field?: string }).field === 'character')
      )
    ).toBe(true);
  });
});

// Direction, and the badge that has to agree with it

describe('direction', () => {
  const CATALOG = relationshipTypes([
    { id: CAST_TYPE, sourceTypes: ['person'], targetTypes: ['title'] },
  ]);

  /**
   * The EXACT request list, not `.some(...)`.
   *
   * `.some(url => direction === 'incoming')` was satisfied by the SECOND request:
   * the section used to fire `outgoing` on the pre-catalog fallback, then fire again
   * when the catalog landed and changed the key. Asserting the whole list is what
   * makes the wasted request — and the state it painted in between — visible.
   */
  it('reads the INCOMING half and issues exactly ONE request', async () => {
    route({
      definition: oneSection(castTable()),
      relationshipTypes: CATALOG,
      sections: { incoming: { rows: [rowDoc(1)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('relationship-row-rel-1')).toBeInTheDocument());
    expect(sectionUrls().map((url) => paramsOf(url).get('direction'))).toEqual(['incoming']);
  });

  /**
   * The state the reader saw between those two requests, and the reason the early direction was a
   * defect rather than a performance note.
   *
   * The catalog is held, so the direction is undecidable. `performedIn`'s OUTGOING
   * half on a Title is empty, so a section that fired the fallback rendered "0
   * links", the designed empty state and a **Link something** button — for a section
   * that has three rows in it. Asserted while the catalog promise is UNSETTLED, which
   * is the only state in which the claim exists.
   */
  it('renders no empty state and no CTA while the catalog has not answered', async () => {
    const catalog = deferred<unknown>();
    mockGet.mockImplementation((url: string) => {
      if (url.startsWith('entity-views/resolve')) {
        return Promise.resolve(envelope(resolved(oneSection(castTable()))));
      }
      if (url.endsWith('/context-summary')) {
        return Promise.resolve(
          envelope(
            summaryDoc({
              entityType: 'title',
              actions: { link: true },
              counts: {
                relationships: [
                  { relationshipType: CAST_TYPE, direction: 'incoming', count: 3 },
                  { relationshipType: CAST_TYPE, direction: 'outgoing', count: 0 },
                ],
                assets: { total: 0, byType: [] },
              },
            })
          )
        );
      }
      if (url === 'entities/types') return Promise.resolve(entityTypes([{ id: 'title' }]));
      if (url === 'entities/relationship-types') return catalog.promise;
      if (url.includes('/sections/relationships')) {
        const direction = paramsOf(url).get('direction');
        const rows = direction === 'incoming' ? [rowDoc(1), rowDoc(2), rowDoc(3)] : [];
        return Promise.resolve({
          data: {
            items: rows,
            pagination: { nextCursor: null, hasMore: false, pageSize: 6 },
          },
          meta: { summary: { total: rows.length } },
        });
      }
      return Promise.resolve(
        envelope({ entityId: ENTITY_ID, entityTypeId: 'title', name: 'Pilot', metadata: {} })
      );
    });
    renderRoute();
    await awaitRenderer();
    // The section FRAME is what both a holding and a firing version render, so it is
    // the handle that cannot pre-decide the outcome.
    await waitFor(() => expect(screen.getByTestId('view-section-cast')).toBeInTheDocument());
    // Then let everything that CAN settle settle, with the catalog still held. A
    // version that fires on the fallback has its (empty) OUTGOING answer by here, so
    // the assertions below are made at the moment the false state would be on screen.
    await settleEverythingElse();

    expect(screen.queryByTestId('relationship-empty-cast')).not.toBeInTheDocument();
    expect(screen.queryByTestId('relationship-empty-cta-cast')).not.toBeInTheDocument();
    expect(screen.queryByTestId('relationship-unbound-cast')).not.toBeInTheDocument();
    // Nothing was asked for, because there was nothing honest to ask for yet.
    expect(sectionUrls()).toEqual([]);
    // And what IS on screen is the pending placeholder.
    expect(screen.getByTestId('relationship-pending-cast')).toBeInTheDocument();

    catalog.resolve(CATALOG);
    await waitFor(() => expect(screen.getByTestId('relationship-row-rel-1')).toBeInTheDocument());
    expect(sectionUrls().map((url) => paramsOf(url).get('direction'))).toEqual(['incoming']);
    expect(screen.queryByTestId('relationship-pending-cast')).not.toBeInTheDocument();
  });

  /**
   * A failed catalog read is an answer: nothing more is coming, so the section stops
   * waiting and takes the `outgoing` fallback rather than showing a skeleton forever.
   */
  it('falls back to outgoing and fires once when the catalog read fails', async () => {
    mockGet.mockImplementation((url: string) => {
      if (url.startsWith('entity-views/resolve')) {
        return Promise.resolve(envelope(resolved(oneSection(castTable()))));
      }
      if (url.endsWith('/context-summary')) {
        return Promise.resolve(envelope(summaryDoc({ entityType: 'title' })));
      }
      if (url === 'entities/types') return Promise.resolve(entityTypes([{ id: 'title' }]));
      if (url === 'entities/relationship-types') return Promise.reject(new Error('catalog down'));
      if (url.includes('/sections/relationships')) {
        return Promise.resolve({
          data: {
            items: [rowDoc(9)],
            pagination: { nextCursor: null, hasMore: false, pageSize: 6 },
          },
          meta: { summary: { total: 1 } },
        });
      }
      return Promise.resolve(
        envelope({ entityId: ENTITY_ID, entityTypeId: 'title', name: 'Pilot', metadata: {} })
      );
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('relationship-row-rel-9')).toBeInTheDocument());
    expect(sectionUrls().map((url) => paramsOf(url).get('direction'))).toEqual(['outgoing']);
  });

  /**
   * The pre-catalog window is not a degradation to report. The warning is for a
   * genuinely undecidable type, and this fixture's type derives fine.
   */
  it('logs no direction warning for a type that derives once the catalog lands', async () => {
    route({
      definition: oneSection(castTable()),
      relationshipTypes: CATALOG,
      sections: { incoming: { rows: [rowDoc(1)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('relationship-row-rel-1')).toBeInTheDocument());
    expect(
      mockLogger.warn.mock.calls.filter(([message]) =>
        String(message).includes('direction could not be derived')
      )
    ).toEqual([]);
  });

  it('honours bindings.direction over the derivation', async () => {
    route({
      definition: oneSection(castTable({ bindings: { direction: 'outgoing' } })),
      relationshipTypes: CATALOG,
      sections: { outgoing: { rows: [rowDoc(1)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('relationship-row-rel-1')).toBeInTheDocument());
    expect(paramsOf(sectionUrls()[sectionUrls().length - 1]).get('direction')).toBe('outgoing');
  });

  /**
   * The assertion the fix exists for.
   *
   * The type has edges BOTH ways and the two counts differ (incoming 2, outgoing
   * 5). The original badge summed them and would read 7; a badge that picked the
   * wrong half would read 5. Only counting the half the section actually rendered
   * gives 2 — and 2 is also the number of rows on screen, which is what "agree"
   * means.
   */
  it('the jump-chip badge counts the same half the rows came from', async () => {
    route({
      definition: body({
        groups: [
          { id: 'cast-group', label: 'Cast' },
          { id: 'about', label: 'About' },
        ],
        sections: [
          castTable({ placement: { group: 'cast-group' } }),
          { id: 'help', component: 'help-block', placement: { group: 'about' } },
        ],
      }),
      relationshipTypes: CATALOG,
      summary: {
        counts: {
          relationships: [
            { relationshipType: CAST_TYPE, direction: 'incoming', count: 2 },
            { relationshipType: CAST_TYPE, direction: 'outgoing', count: 5 },
          ],
          assets: { total: 0, byType: [] },
        },
      },
      sections: { incoming: { rows: [rowDoc(1), rowDoc(2)], total: 2 } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getAllByTestId(/^relationship-table-row-/)).toHaveLength(2));
    expect(screen.getByTestId('jump-chip-count-cast-group')).toHaveTextContent('2');
  });
});

// Edge columns

describe('edge-metadata columns', () => {
  const withEdges = castTable({
    relationshipProfile: {
      relationshipType: CAST_TYPE,
      // Neither alphabetical nor the metadata object's key order below.
      edgeFields: ['role', 'character', 'billing'],
    },
  });

  it('renders the authored columns in the authored order, and no column nobody authored', async () => {
    route({
      definition: oneSection(withEdges),
      sections: {
        outgoing: {
          rows: [rowDoc(1, { metadata: { billing: 2, character: 'Ada', role: 'Lead' } })],
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('relationship-table-cast')).toBeInTheDocument());
    const headers = within(screen.getByTestId('relationship-table-cast')).getAllByRole(
      'columnheader'
    );
    expect(headers.map((header) => header.textContent)).toEqual([
      'VIEW_RENDERER.RELATIONSHIP_COLUMN_NAME',
      'Role',
      'Character',
      'Billing',
    ]);
  });

  it('keeps a column whose field this row does not carry, and renders an em-dash', async () => {
    route({
      definition: oneSection({ ...withEdges, hideEmptyFields: false }),
      sections: { outgoing: { rows: [rowDoc(1, { metadata: { role: 'Lead' } })] } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('relationship-cell-rel-1-role')).toHaveTextContent('Lead')
    );
    // The column stayed and the cell says "nothing here" rather than vanishing.
    expect(screen.getByTestId('relationship-column-character')).toBeInTheDocument();
    expect(screen.getByTestId('relationship-cell-rel-1-character')).toHaveTextContent('\u2014');
  });

  it('never prints [object Object] for a value it cannot draw', async () => {
    route({
      definition: oneSection({ ...withEdges, hideEmptyFields: false }),
      sections: {
        outgoing: { rows: [rowDoc(1, { metadata: { role: { nested: true }, character: 'Ada' } })] },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('relationship-cell-rel-1-character')).toHaveTextContent('Ada')
    );
    const cell = screen.getByTestId('relationship-cell-rel-1-role');
    expect(cell).toHaveTextContent('\u2014');
    expect(cell.textContent).not.toContain('object');
  });

  it('renders an ISO date as mono text rather than a pill', async () => {
    route({
      definition: oneSection(
        castTable({
          relationshipProfile: { relationshipType: CAST_TYPE, edgeFields: ['firstAppearance'] },
        })
      ),
      sections: {
        outgoing: { rows: [rowDoc(1, { metadata: { firstAppearance: '2026-03-01' } })] },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('relationship-cell-rel-1-firstAppearance')).toBeInTheDocument()
    );
    const cell = screen.getByTestId('relationship-cell-rel-1-firstAppearance');
    expect(cell.querySelector('.font-mono')).not.toBeNull();
  });

  /**
   * The other three treatments, through the DOM.
   *
   * `date` and `absent` were the only ones a rendered row covered, so the model's
   * `tag` / `text` / `date-range` verdicts reached a `Chip` / a clamped `<span>` /
   * mono text only by inspection. Each row asserts the element the treatment
   * produces AND the element the neighbouring treatment would have produced,
   * because "is a chip" and "is not mono" are different claims.
   */
  describe('each value treatment reaches its own element', () => {
    async function renderCell(field: string, value: unknown) {
      route({
        definition: oneSection(
          castTable({
            relationshipProfile: { relationshipType: CAST_TYPE, edgeFields: [field] },
          })
        ),
        sections: { outgoing: { rows: [rowDoc(1, { metadata: { [field]: value } })] } },
      });
      renderRoute();
      await awaitRenderer();
      await waitFor(() =>
        expect(screen.getByTestId(`relationship-cell-rel-1-${field}`)).toBeInTheDocument()
      );
      return screen.getByTestId(`relationship-cell-rel-1-${field}`);
    }

    it('a short string renders as an inert chip, not mono text', async () => {
      const cell = await renderCell('role', 'Lead');
      expect(cell).toHaveTextContent('Lead');
      expect(cell.querySelector('.font-mono')).toBeNull();
      // `Chip` is a `<span>` and stays inert inside a row that is itself an anchor.
      const chip = cell.querySelector('span');
      expect(chip).not.toBeNull();
      expect(cell.querySelector('button')).toBeNull();
    });

    it('a long string renders as clamped plain text, not a chip', async () => {
      const sentence = 'A very long note that is plainly a sentence and not a tag at all';
      const cell = await renderCell('note', sentence);
      expect(cell).toHaveTextContent(sentence);
      expect(cell.querySelector('.line-clamp-1')).not.toBeNull();
      expect(cell.querySelector('.font-mono')).toBeNull();
    });

    /**
     * Decision 16: a relationship attribute with no typed field is drawn as stored. A string
     * of two years is a chip whatever the field is called, because no name or shape rule
     * reads it as a range.
     */
    it.each(['creditRange', 'note'])(
      'a year pair under the field name %s is a chip, not a range',
      async (field) => {
        const cell = await renderCell(field, '2024-2025');
        expect(cell.querySelector('.font-mono')).toBeNull();
        expect(cell).toHaveTextContent('2024-2025');
      }
    );

    /**
     * A DATE-ONLY edge value shows the day the payload stated.
     *
     * `formatDate('2024-05-01')` is `new Date(...)` at midnight **UTC** formatted
     * **locally**, so this cell rendered "Apr 30, 2024" for every reader west of
     * Greenwich — a day no payload carried. It is the bare-year bug this file already
     * guards (`isYearOnlyPart`) one precision up, and it shipped for an epic.
     *
     * `edgeDateText` now routes date-only parts through `localCalendarDate`, the guard
     * the support sections wrote and exported from a `.ts` model — one helper, two consumers.
     *
     * Discriminating on every machine: `vitest.config.ts` pins `TZ=America/New_York`, a
     * negative offset, so the unguarded implementation renders the previous day here
     * rather than only on a developer's laptop.
     */
    it('renders a date-only edge value as the STATED calendar day', async () => {
      const cell = await renderCell('startedOn', '2024-05-01');
      const mono = cell.querySelector('.font-mono');
      expect(mono).not.toBeNull();
      // The stated Y/M/D, asserted through the same locale formatter the cell uses so
      // the row states the DAY rather than a formatting convention.
      const stated = new Intl.DateTimeFormat(undefined, {
        year: 'numeric',
        month: 'short',
        day: 'numeric',
      }).format(new Date(2024, 4, 1));
      expect(mono?.textContent).toBe(stated);
      expect(mono?.textContent).toContain('2024');
      // The shifted rendering, named so the row cannot pass by accident.
      expect(mono?.textContent).not.toBe(
        new Intl.DateTimeFormat(undefined, {
          year: 'numeric',
          month: 'short',
          day: 'numeric',
        }).format(new Date(2024, 3, 30))
      );
    });

    /**
     * The `date-range` arm renders `edgeDateText` TWICE per row, so the same shift used
     * to land on both halves of every range cell.
     */
    it('renders BOTH halves of a date range as the stated calendar days', async () => {
      const cell = await renderCell('creditRange', '2024-05-01/2024-06-01');
      const mono = cell.querySelector('.font-mono');
      const dayOf = (year: number, month: number, day: number) =>
        new Intl.DateTimeFormat(undefined, {
          year: 'numeric',
          month: 'short',
          day: 'numeric',
        }).format(new Date(year, month, day));
      expect(mono?.textContent).toBe(`${dayOf(2024, 4, 1)}\u2013${dayOf(2024, 5, 1)}`);
    });
  });
});

// The provenance column

describe('the "linked" column', () => {
  // Who made the link is a column an author asks for, not one every table carries.
  const castTableWithLinked = () =>
    castTable({
      relationshipProfile: { relationshipType: CAST_TYPE, tableColumns: [{ source: 'linked' }] },
    });

  it('names who made the link and when, and never prints the actor id', async () => {
    const PIPELINE_ID = '09f0a099-345c-4464-9a8f-d28b2c78262d';
    route({
      definition: oneSection(castTableWithLinked()),
      sections: {
        outgoing: {
          rows: [
            rowDoc(1, {
              createdBy: PIPELINE_ID,
              linkedBy: {
                type: 'pipeline',
                id: PIPELINE_ID,
                name: 'Live interviews',
                executionId: 'exec-9',
              },
            }),
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    const cell = await screen.findByTestId('relationship-provenance-rel-1');
    await waitFor(() => expect(cell).toHaveTextContent('Live interviews'));
    expect(cell).toHaveTextContent('ACTIVITY.ACTOR_PIPELINE');
    expect(cell).toHaveTextContent('VIEW_RENDERER.RELATIONSHIP_LINKED_ON');
    // The id is what this column used to print. It names nothing to a reader.
    expect(cell.textContent).not.toContain(PIPELINE_ID);
  });

  it('does not print an id the read plane could not name', async () => {
    // A row with no `linkedBy`: projected before the block existed. The id is most
    // likely a pipeline's, and the directory does not know it as a person.
    route({
      definition: oneSection(castTableWithLinked()),
      sections: { outgoing: { rows: [rowDoc(1, { createdBy: 'pipe-legacy-id' })] } },
    });
    renderRoute();
    await awaitRenderer();

    const cell = await screen.findByTestId('relationship-provenance-rel-1');
    await waitFor(() => expect(cell).toHaveTextContent('VIEW_RENDERER.METADATA_UNKNOWN_AUTHOR'));
    expect(cell.textContent).not.toContain('pipe-legacy-id');
  });

  it('says the author is unknown rather than rendering a blank cell', async () => {
    route({
      definition: oneSection(castTableWithLinked()),
      sections: { outgoing: { rows: [rowDoc(1, { createdBy: null })] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('relationship-provenance-rel-1')).toHaveTextContent(
        'VIEW_RENDERER.METADATA_UNKNOWN_AUTHOR'
      )
    );
  });
});

// Navigation

describe('every row navigates to the counterpart resolved view', () => {
  it('is a real anchor carrying the counterpart href', async () => {
    route({
      definition: oneSection(castTable()),
      sections: { outgoing: { rows: [rowDoc(1, { entityId: 'ent-42' })] } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('relationship-row-rel-1')).toBeInTheDocument());
    const anchor = screen.getByTestId('relationship-row-rel-1');
    expect(anchor.tagName).toBe('A');
    expect(anchor).toHaveAttribute('href', '/metadata/entities/ent-42');
  });

  it('emits pivot telemetry carrying the relationship type', async () => {
    route({
      definition: oneSection(castTable()),
      sections: { outgoing: { rows: [rowDoc(1, { entityId: 'ent-42' })] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('relationship-row-rel-1')).toBeInTheDocument());

    await userEvent.click(screen.getByTestId('relationship-row-rel-1'));
    expect(pivots()).toHaveLength(1);
    expect(pivots()[0]).toMatchObject({
      fromEntityId: ENTITY_ID,
      toEntityId: 'ent-42',
      via: 'relationship-row',
      relationshipType: CAST_TYPE,
    });
  });

  /** The explicit exception: a tombstone has no live target, so it is not a link. */
  it('renders a tombstoned counterpart as a flagged non-anchor beside a live row', async () => {
    route({
      definition: oneSection(castTable()),
      sections: {
        outgoing: {
          rows: [rowDoc(1, { tombstone: true, title: 'Deleted person' }), rowDoc(2)],
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('relationship-row-rel-2')).toBeInTheDocument());
    const dead = screen.getByTestId('relationship-row-rel-1');
    // Present, named, and flagged — the edge is truth, the link is not.
    expect(dead).toHaveTextContent('Deleted person');
    expect(dead.tagName).not.toBe('A');
    expect(dead).toHaveAttribute('data-tombstone', 'true');
    // The marking a screen reader can actually perceive. A class and a
    // `data-` attribute reach nothing, so this is the assertion that fails
    // if the tombstone marking is deleted.
    expect(dead).toHaveTextContent('VIEW_RENDERER.GRAPH_TOMBSTONE_ANNOUNCEMENT');
    // The live sibling in the same table IS an anchor, so this is the tombstone
    // rule rather than the whole table failing to link.
    expect(screen.getByTestId('relationship-row-rel-2').tagName).toBe('A');
  });

  /** A counterpart in Trash still opens (read-only), and says so. */
  it('links a counterpart in Trash and marks it In trash', async () => {
    route({
      definition: oneSection(castTable()),
      sections: {
        outgoing: {
          rows: [
            rowDoc(1, { tombstone: true, status: 'trashed', title: 'Binned person' }),
            rowDoc(2, { tombstone: true, status: 'gone', title: 'Purged person' }),
            rowDoc(3),
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('relationship-row-rel-1')).toBeInTheDocument());
    const binned = screen.getByTestId('relationship-row-rel-1');
    expect(binned.tagName).toBe('A');
    expect(binned).toHaveAttribute('href', expect.stringContaining('ent-c1'));
    expect(screen.getByTestId('relationship-row-rel-1-in-trash')).toHaveTextContent(
      'RELATIONSHIPS.IN_TRASH'
    );
    // A purged counterpart stays a non-anchor tombstone with no In trash badge.
    const purged = screen.getByTestId('relationship-row-rel-2');
    expect(purged.tagName).not.toBe('A');
    expect(screen.queryByTestId('relationship-row-rel-2-in-trash')).toBeNull();
    // A live row has no badge.
    expect(screen.queryByTestId('relationship-row-rel-3-in-trash')).toBeNull();
  });
});

// The cards renderer

describe('the cards renderer', () => {
  const cards = (renderer: 'cards' | 'map-linked-cards'): ViewSectionDefinition => ({
    id: 'related',
    component: 'relationship-list',
    label: 'Related',
    relationshipProfile: { relationshipType: CAST_TYPE, renderer },
  });

  /**
   * The card is the SAME component the entities LIST renders (`PresentationCard`), so a
   * person looks identical on both surfaces. It used to be `CompactEntityCard`, which is
   * why one entity rendered as two different cards depending on where you stood.
   *
   * `PresentationCard` needs no `CardConfigProvider` — it takes its box and fit as props —
   * so a rendered card also asserts that nothing in this tree throws for a missing one.
   */
  it.each(['cards', 'map-linked-cards'] as const)(
    "%s renders the entity list's own card, with no card config provider",
    async (renderer) => {
      route({
        definition: oneSection(cards(renderer)),
        sections: { outgoing: { rows: [rowDoc(1)] } },
      });
      renderRoute();
      await awaitRenderer();

      await waitFor(() =>
        expect(screen.getByTestId('relationship-card-rel-1')).toBeInTheDocument()
      );
      expect(screen.getByTestId('entity-presentation-card')).toBeInTheDocument();
      expect(screen.getByTestId('entity-presentation-card-title')).toHaveTextContent('Person 1');
      expect(screen.queryByTestId('feature-error-fallback')).not.toBeInTheDocument();
      expect(screen.getByTestId('relationship-card-rel-1')).toHaveAttribute(
        'href',
        '/metadata/entities/ent-c1'
      );
    }
  );

  it('falls back to the monogram when the counterpart has no thumbnail', async () => {
    route({
      definition: oneSection(cards('cards')),
      sections: { outgoing: { rows: [rowDoc(1, { thumbnail: null })] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('entity-presentation-card-media')).toHaveAttribute(
        'data-key-art-state',
        'monogram'
      )
    );
  });

  /**
   * A card's summary rows are the LINK's own fields, in the author's order — the
   * counterpart snapshot carries no metadata, but the edge does. Found live: the shipped
   * narrative-location page authored scope, period and note on its depiction cards and
   * none of them rendered. Capped at the card's three rows; a field the edge does not
   * carry keeps its row as a miss rather than vanishing.
   */
  it.each(['cards', 'map-linked-cards'] as const)(
    "%s shows the section's edge fields as the card's summary rows",
    async (renderer) => {
      route({
        definition: oneSection({
          ...cards(renderer),
          hideEmptyFields: false,
          relationshipProfile: {
            relationshipType: CAST_TYPE,
            renderer,
            edgeFields: ['creditedAs', 'startDate', 'missing', 'note'],
          },
        }),
        sections: {
          outgoing: {
            rows: [
              rowDoc(1, {
                metadata: { creditedAs: 'Young Example', startDate: '2014', note: 'dropped' },
              }),
            ],
          },
        },
      });
      renderRoute();
      await awaitRenderer();

      const rows = await screen.findByTestId('entity-presentation-card-columns');
      expect(rows).toHaveTextContent('Young Example');
      expect(rows).toHaveTextContent('2014');
      // The fourth authored field is past the card's three rows.
      expect(rows).not.toHaveTextContent('dropped');
    }
  );

  it('draws no summary rows when the section authors no edge fields', async () => {
    route({
      definition: oneSection(cards('cards')),
      sections: { outgoing: { rows: [rowDoc(1, { metadata: { creditedAs: 'Unasked' } })] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('relationship-card-rel-1')).toBeInTheDocument());
    expect(screen.queryByTestId('entity-presentation-card-columns')).not.toBeInTheDocument();
    expect(screen.queryByText('Unasked')).not.toBeInTheDocument();
  });

  /*
    `relationshipProfile.via`: the read carries the second hop, the
    rows face its far side, and each card names the entity the row was reached through. The
    section is countless and offers no link CTA — a second hop cannot be linked into.
  */
  it('a two-hop section reads the second hop and names what each row came through', async () => {
    route({
      definition: oneSection({
        ...cards('cards'),
        relationshipProfile: {
          relationshipType: CAST_TYPE,
          renderer: 'cards',
          via: { relationshipType: 'uses-location', direction: 'outgoing' },
          edgeFields: ['note'],
        },
      }),
      sections: {
        outgoing: {
          rows: [
            {
              ...rowDoc(1, { metadata: { note: 'front porch' } }),
              via: { entityId: 'pscn-1', title: 'Sc 12 pt 1', entityTypeId: 'production-scene' },
            },
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    const rows = await screen.findByTestId('entity-presentation-card-columns');
    expect(rows).toHaveTextContent('VIEW_RENDERER.RELATIONSHIP_VIA');
    expect(rows).toHaveTextContent('Sc 12 pt 1');
    expect(rows).toHaveTextContent('front porch');
    const [url] = sectionUrls();
    expect(paramsOf(url).get('viaRelationshipType')).toBe('uses-location');
    expect(paramsOf(url).get('viaDirection')).toBe('outgoing');
  });

  /**
   * `renderer: 'timeline'` is legal on a relationship-list section per the schema,
   * and the timeline visual is the `timeline` component. The rows still render as a list —
   * never nothing.
   */
  it('degrades an unimplemented renderer to the list rather than blanking', async () => {
    route({
      definition: oneSection({
        id: 'related',
        component: 'relationship-list',
        label: 'Related',
        relationshipProfile: { relationshipType: CAST_TYPE, renderer: 'timeline' },
      }),
      sections: { outgoing: { rows: [rowDoc(1)] } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('relationship-row-rel-1')).toBeInTheDocument());
    expect(screen.queryByTestId('relationship-card-rel-1')).not.toBeInTheDocument();
  });
});

// The chips renderer — for counterparts that have no art (topics)

describe('the chips renderer', () => {
  const chips = (edgeFields?: string[]): ViewSectionDefinition => ({
    id: 'topics',
    component: 'relationship-list',
    label: 'Topics',
    relationshipProfile: {
      relationshipType: CAST_TYPE,
      renderer: 'chips',
      ...(edgeFields ? { edgeFields } : {}),
    },
  });

  it('renders one linked pill per row, in a grid, not a card and not a list row', async () => {
    route({
      definition: oneSection(chips()),
      sections: { outgoing: { rows: [rowDoc(1), rowDoc(2)] } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('relationship-chip-rel-1')).toBeInTheDocument());
    expect(screen.getByTestId('relationship-chips-topics').tagName).toBe('UL');
    expect(screen.getByTestId('relationship-chip-rel-1')).toHaveAttribute(
      'href',
      '/metadata/entities/ent-c1'
    );
    expect(screen.getByTestId('relationship-chip-rel-1')).toHaveTextContent('Person 1');
    expect(screen.getByTestId('relationship-chip-rel-2')).toBeInTheDocument();
    expect(screen.queryByTestId('relationship-card-rel-1')).not.toBeInTheDocument();
    expect(screen.queryByTestId('relationship-row-rel-1')).not.toBeInTheDocument();
    expect(screen.queryByTestId('feature-error-fallback')).not.toBeInTheDocument();
  });

  it('shows the FIRST configured edge column as the pill detail, and nothing when none', async () => {
    route({
      definition: oneSection(chips(['note', 'relevance'])),
      sections: {
        outgoing: {
          rows: [
            rowDoc(1, { metadata: { note: 'Spring statement', relevance: 'high' } }),
            rowDoc(2, { metadata: {} }),
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('relationship-chip-rel-1')).toBeInTheDocument());
    expect(screen.getByTestId('relationship-chip-detail-rel-1')).toHaveTextContent(
      'Spring statement'
    );
    expect(screen.getByTestId('relationship-chip-detail-rel-1')).not.toHaveTextContent('high');
    // A chip with no value for the column shows NO detail — unlike a table cell, a pill
    // has no alignment to hold, so an em-dash filler would just be clutter.
    expect(screen.queryByTestId('relationship-chip-detail-rel-2')).not.toBeInTheDocument();
  });
});

// counterpartTypes — the profile's counterpart filter reaches the wire

describe('counterpartTypes', () => {
  it('threads the profile filter to the section request, comma-joined', async () => {
    route({
      definition: oneSection({
        id: 'mentions',
        component: 'relationship-list',
        label: 'Mentions',
        relationshipProfile: {
          relationshipType: CAST_TYPE,
          renderer: 'cards',
          counterpartTypes: ['person', 'organization'],
        },
      }),
      sections: { outgoing: { rows: [rowDoc(1)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(sectionUrls().length).toBeGreaterThan(0));

    const url = sectionUrls()[0];
    expect(url).toContain('counterpartTypes=person%2Corganization');
  });

  it('sends no filter parameter when the profile names none', async () => {
    route({
      definition: oneSection({
        id: 'mentions',
        component: 'relationship-list',
        label: 'Mentions',
        relationshipProfile: { relationshipType: CAST_TYPE, renderer: 'cards' },
      }),
      sections: { outgoing: { rows: [rowDoc(1)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(sectionUrls().length).toBeGreaterThan(0));

    expect(sectionUrls()[0]).not.toContain('counterpartTypes');
  });
});

// The sequence strip

describe('the sequence strip', () => {
  const strip = (): ViewSectionDefinition => ({
    id: 'seq',
    component: 'sequence-strip',
    label: 'Sequence',
    relationshipProfile: { relationshipType: 'nextEpisode' },
  });

  it('issues two reads on the same type, one per direction', async () => {
    route({
      definition: oneSection(strip()),
      sections: {
        incoming: { rows: [rowDoc(1, { relationshipType: 'nextEpisode', title: 'Episode 3' })] },
        outgoing: { rows: [rowDoc(2, { relationshipType: 'nextEpisode', title: 'Episode 5' })] },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(sectionUrls()).toHaveLength(2));
    const directions = sectionUrls().map((url) => paramsOf(url).get('direction'));
    expect([...directions].sort()).toEqual(['incoming', 'outgoing']);
    expect(
      sectionUrls().every((url) => paramsOf(url).get('relationshipType') === 'nextEpisode')
    ).toBe(true);
  });

  it('puts the incoming edge in PREV and the outgoing edge in NEXT', async () => {
    route({
      definition: oneSection(strip()),
      sections: {
        incoming: { rows: [rowDoc(1, { relationshipType: 'nextEpisode', title: 'Episode 3' })] },
        outgoing: { rows: [rowDoc(2, { relationshipType: 'nextEpisode', title: 'Episode 5' })] },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('sequence-strip-prev-seq')).toBeInTheDocument());
    expect(screen.getByTestId('sequence-strip-prev-seq')).toHaveTextContent('Episode 3');
    expect(screen.getByTestId('sequence-strip-next-seq')).toHaveTextContent('Episode 5');
  });

  /** It is the page you are already on: a link here would be a no-op tab stop. */
  it('renders the current card as a non-interactive element beside two anchors', async () => {
    route({
      definition: oneSection(strip()),
      sections: {
        incoming: { rows: [rowDoc(1, { relationshipType: 'nextEpisode' })] },
        outgoing: { rows: [rowDoc(2, { relationshipType: 'nextEpisode' })] },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('sequence-strip-current-seq')).toBeInTheDocument()
    );
    const current = screen.getByTestId('sequence-strip-current-seq');
    expect(current.tagName).not.toBe('A');
    expect(current).toHaveAttribute('aria-current', 'page');
    // Its two neighbours in the SAME strip are anchors, so this is the current-card
    // rule rather than the strip failing to link at all.
    expect(screen.getByTestId('sequence-strip-prev-seq').tagName).toBe('A');
    expect(screen.getByTestId('sequence-strip-next-seq').tagName).toBe('A');
  });

  it('keeps the three-slot shape with one neighbour', async () => {
    route({
      definition: oneSection(strip()),
      sections: {
        outgoing: { rows: [rowDoc(2, { relationshipType: 'nextEpisode', title: 'Episode 5' })] },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('sequence-strip-next-seq')).toBeInTheDocument());
    expect(screen.getByTestId('sequence-strip-prev-end-seq')).toBeInTheDocument();
    expect(screen.queryByTestId('sequence-strip-prev-seq')).not.toBeInTheDocument();
  });

  it('renders the designed empty state with no neighbours either way', async () => {
    route({ definition: oneSection(strip()) });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('relationship-empty-seq')).toBeInTheDocument());
  });

  it('emits pivot telemetry tagged as the strip', async () => {
    route({
      definition: oneSection(strip()),
      sections: {
        outgoing: {
          rows: [rowDoc(2, { relationshipType: 'nextEpisode', entityId: 'ent-next' })],
        },
      },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('sequence-strip-next-seq')).toBeInTheDocument());

    await userEvent.click(screen.getByTestId('sequence-strip-next-seq'));
    expect(pivots()[0]).toMatchObject({
      toEntityId: 'ent-next',
      via: 'sequence-strip',
      relationshipType: 'nextEpisode',
    });
  });
});

// Hierarchy cards

describe('hierarchy cards', () => {
  const hierarchy = (): ViewSectionDefinition => ({
    id: 'chain',
    component: 'hierarchy-cards',
    label: 'Part of',
    relationshipProfile: { relationshipType: 'partOf' },
  });

  const ANCESTRY = [
    {
      relationshipType: 'partOf',
      truncated: false,
      chain: [
        { entityId: 's1', title: 'Season 1', entityTypeId: 'season', tombstone: false },
        { entityId: 'sh1', title: 'The Show', entityTypeId: 'show', tombstone: false },
      ],
    },
  ];

  /** The whole point of reading the summary: it costs zero requests. */
  it('issues NO relationship read at all', async () => {
    route({ definition: oneSection(hierarchy()), summary: { ancestry: ANCESTRY } });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('hierarchy-cards-chain')).toBeInTheDocument());
    expect(sectionUrls()).toEqual([]);
  });

  it('renders the ancestors root-first, matching the breadcrumb', async () => {
    route({ definition: oneSection(hierarchy()), summary: { ancestry: ANCESTRY } });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('hierarchy-cards-chain')).toBeInTheDocument());
    const labels = within(screen.getByTestId('hierarchy-cards-chain'))
      .getAllByTestId('entity-presentation-card-title')
      .map((node) => node.textContent);
    expect(labels).toEqual(['The Show', 'Season 1']);
  });

  it('links a live ancestor and flags a tombstoned one in the same chain', async () => {
    route({
      definition: oneSection(hierarchy()),
      summary: {
        ancestry: [
          {
            relationshipType: 'partOf',
            truncated: false,
            chain: [
              { entityId: 's1', title: 'Season 1', entityTypeId: 'season', tombstone: true },
              { entityId: 'sh1', title: 'The Show', entityTypeId: 'show', tombstone: false },
            ],
          },
        ],
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('hierarchy-card-sh1-0')).toBeInTheDocument());
    const live = screen.getByTestId('hierarchy-card-sh1-0');
    expect(live.tagName).toBe('A');
    expect(live).toHaveAttribute('href', '/metadata/entities/sh1');
    const dead = screen.getByTestId('hierarchy-card-s1-1');
    expect(dead.tagName).not.toBe('A');
    expect(dead).toHaveAttribute('data-tombstone', 'true');
    // The marking a screen reader can actually perceive. A class and a
    // `data-` attribute reach nothing, so this is the assertion that fails
    // if the tombstone marking is deleted.
    expect(dead).toHaveTextContent('VIEW_RENDERER.GRAPH_TOMBSTONE_ANNOUNCEMENT');
  });

  it('draws THE entity card — the same one a participant row and the list draw', async () => {
    /*
      An ancestor and a participant are both entity cards, so they are one component
      (`SectionEntityCard` → `PresentationCard`) sized by one grid ladder. This section drew
      `CompactEntityCard` instead, so a page with both showed two different cards for the
      same kind of thing.
    */
    route({ definition: oneSection(hierarchy()), summary: { ancestry: ANCESTRY } });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('hierarchy-cards-chain')).toBeInTheDocument());

    expect(
      within(screen.getByTestId('hierarchy-cards-chain')).getAllByTestId('entity-presentation-card')
    ).toHaveLength(2);
  });

  it('uses the type monogram — the summary chain carries no thumbnail', async () => {
    route({ definition: oneSection(hierarchy()), summary: { ancestry: ANCESTRY } });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('hierarchy-cards-chain')).toBeInTheDocument());
    expect(
      within(screen.getByTestId('hierarchy-cards-chain')).getAllByTestId(
        'entity-presentation-card-media-monogram'
      )
    ).toHaveLength(2);
  });

  /**
   * The summary races resolution, so this component renders before its only
   * data source lands. It must not answer "no ancestors" then — that is a claim.
   */
  it('renders a pending placeholder before the summary lands, not the empty state', async () => {
    const contextSummary = deferred<unknown>();
    mockGet.mockImplementation((url: string) => {
      if (url.startsWith('entity-views/resolve')) {
        return Promise.resolve(envelope(resolved(oneSection(hierarchy()))));
      }
      if (url.endsWith('/context-summary')) return contextSummary.promise;
      if (url === 'entities/types') return Promise.resolve(entityTypes([{ id: 'episode' }]));
      if (url === 'entities/relationship-types') {
        return Promise.resolve(relationshipTypes(boundTypesOf(oneSection(hierarchy()))));
      }
      return Promise.resolve(
        envelope({ entityId: ENTITY_ID, entityTypeId: 'episode', name: 'Pilot', metadata: {} })
      );
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('hierarchy-pending-chain')).toBeInTheDocument());
    expect(screen.queryByTestId('relationship-empty-chain')).not.toBeInTheDocument();

    contextSummary.resolve(envelope(summaryDoc({ entityType: 'episode', ancestry: ANCESTRY })));
    await waitFor(() => expect(screen.getByTestId('hierarchy-cards-chain')).toBeInTheDocument());
    expect(screen.queryByTestId('hierarchy-pending-chain')).not.toBeInTheDocument();
  });

  it('renders the designed empty state for an entity with no ancestry of that type', async () => {
    route({ definition: oneSection(hierarchy()), summary: { ancestry: [] } });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('relationship-empty-chain')).toBeInTheDocument());
  });

  it('emits pivot telemetry tagged as a hierarchy card', async () => {
    route({ definition: oneSection(hierarchy()), summary: { ancestry: ANCESTRY } });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('hierarchy-card-sh1-0')).toBeInTheDocument());

    await userEvent.click(screen.getByTestId('hierarchy-card-sh1-0'));
    expect(pivots()[0]).toMatchObject({
      toEntityId: 'sh1',
      via: 'hierarchy-card',
      relationshipType: 'partOf',
    });
  });
});

// The skeleton / row-count agreement

describe('the preview size that sized the skeleton is the size that is requested', () => {
  /**
   * One number drives both, so a lazy arrival cannot reflow the page. The section is
   * placed THIRD so it is genuinely deferred (the first two render eagerly), which
   * is the only state in which the skeleton exists to be measured.
   *
   * The heights are `SECTION_SKELETONS`' per-row values (table 39, list 44, cards
   * 190) plus each renderer's `chrome` addend (70 for a table — count line, `<thead>`
   * and footer; 43 for the other two — count line and footer). `sectionSkeletons.ts`
   * composes those from the class literals; this row only checks that the number the
   * placeholder publishes is the number the model produces for the same preview size.
   *
   * The `columns` term is the grid's **NARROW** column count, not its design-width one.
   * The class is two-tier (`grid-cols-2 sm:grid-cols-3`), so
   * dividing by 3 was true at exactly one breakpoint and UNDER-reserved by a whole card row
   * below `sm`, which is the direction that moves everything beneath the section. The cards
   * row uses `previewSize: 6` deliberately: `ceil(6 / 2) = 3` and `ceil(6 / 3) = 2`, so the
   * two divisors give different answers and this row can tell them apart.
   */
  it.each([
    ['relationship-table', undefined, 3, 39, 70, 1],
    ['relationship-list', undefined, 4, 44, 43, 1],
    // The cards renderer is a GRID, so its reservation is the number of
    // WRAPPED rows. It shipped as `mode: 'items'`, which reserved six card heights for two
    // rendered rows.
    ['relationship-list', 'cards', 6, 190, 43, 2],
  ] as const)(
    '%s (renderer %s) reserves ceil(previewSize / narrowColumns) × %d px + %d and asks for previewSize rows',
    async (component, renderer, previewSize, rowHeight, chrome, columns) => {
      route({
        definition: body({
          sections: [
            { id: 'a', component: 'help-block' },
            { id: 'b', component: 'help-block' },
            {
              id: 'rows',
              component,
              label: 'Rows',
              relationshipProfile: {
                relationshipType: CAST_TYPE,
                previewSize,
                ...(renderer ? { renderer } : {}),
              },
            },
          ],
        }),
        sections: {
          outgoing: { rows: Array.from({ length: 9 }, (_, i) => rowDoc(i + 1)), total: 9 },
        },
      });
      renderRoute();
      await awaitRenderer();

      const skeleton = await waitFor(() => screen.getByTestId('view-section-skeleton-rows'));
      expect(skeleton).toHaveAttribute(
        'data-skeleton-height',
        String(Math.ceil(previewSize / columns) * rowHeight + chrome)
      );
      // The deferred section has not asked for anything yet — that is what deferred
      // means, and it is why the skeleton's number is the only one on screen.
      expect(sectionUrls()).toEqual([]);
    }
  );

  /**
   * The cards grid paints the class its own spec declares, and `hierarchy-cards` does too —
   * it was the last grid in the feature with a hardcoded class, i.e. the one grid that could
   * still drift away from its own placeholder.
   */
  it('the cards grid and the hierarchy grid both paint their registered class', async () => {
    route({
      definition: body({
        sections: [
          {
            id: 'cards',
            component: 'relationship-list',
            label: 'Locations',
            relationshipProfile: { relationshipType: CAST_TYPE, renderer: 'cards' },
          },
          {
            id: 'chain',
            component: 'hierarchy-cards',
            label: 'Part of',
            relationshipProfile: { relationshipType: 'partOf' },
          },
        ],
      }),
      summary: {
        entityType: 'episode',
        ancestry: [
          {
            relationshipType: 'partOf',
            truncated: false,
            chain: [{ entityId: 'sh1', title: 'The Show', entityTypeId: 'show', tombstone: false }],
          },
        ],
      },
      sections: { outgoing: { rows: [rowDoc(1)], total: 1 } },
    });
    renderRoute();
    await awaitRenderer();

    const chain = await waitFor(() => screen.getByTestId('hierarchy-cards-chain'));
    expect(chain.className).toContain(SKELETON_GRIDS.hierarchyCards.className);
    // …and the reserved height now wraps rather than reserving one row per ancestor.
    expect(
      sectionSkeletonItemsHeight({ id: 'chain', component: 'hierarchy-cards' }, undefined)
    ).toBe(2 * 90);
  });

  it('renders exactly the preview size once mounted', async () => {
    route({
      definition: oneSection(
        castTable({ relationshipProfile: { relationshipType: CAST_TYPE, previewSize: 3 } })
      ),
      sections: {
        outgoing: { rows: Array.from({ length: 9 }, (_, i) => rowDoc(i + 1)), total: 9 },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getAllByTestId(/^relationship-table-row-/)).toHaveLength(3));
    expect(paramsOf(sectionUrls()[0]).get('pageSize')).toBe('3');
  });
});

// Empty columns and empty sections

describe('hiding empty columns and empty sections', () => {
  const edges = (overrides: Partial<ViewSectionDefinition> = {}) =>
    castTable({
      relationshipProfile: { relationshipType: CAST_TYPE, edgeFields: ['role', 'character'] },
      ...overrides,
    });

  it('drops an edge column that no loaded row fills, keeping the authored order of the rest', async () => {
    route({
      definition: oneSection(edges()),
      sections: {
        outgoing: {
          rows: [
            rowDoc(1, { metadata: { role: 'Lead' } }),
            rowDoc(2, { metadata: { role: 'Aide' } }),
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('relationship-cell-rel-1-role')).toHaveTextContent('Lead')
    );
    expect(screen.queryByTestId('relationship-column-character')).not.toBeInTheDocument();
    expect(screen.queryByTestId('relationship-cell-rel-1-character')).not.toBeInTheDocument();
  });

  it('keeps an edge column when a single row has a value', async () => {
    route({
      definition: oneSection(edges()),
      sections: {
        outgoing: {
          rows: [
            rowDoc(1, { metadata: { role: 'Lead' } }),
            rowDoc(2, { metadata: { role: 'Aide', character: 'Ada' } }),
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('relationship-cell-rel-2-character')).toHaveTextContent('Ada')
    );
    expect(screen.getByTestId('relationship-cell-rel-1-character')).toHaveTextContent('\u2014');
  });

  it('keeps every authored column when the section turns hideEmptyFields off', async () => {
    route({
      definition: oneSection(edges({ hideEmptyFields: false })),
      sections: { outgoing: { rows: [rowDoc(1, { metadata: { role: 'Lead' } })] } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('relationship-column-character')).toBeInTheDocument()
    );
  });

  it('takes a section with no rows off the page when hideWhenEmpty is on, and only then', async () => {
    route({
      definition: oneSection(edges({ hideWhenEmpty: true })),
      sections: { outgoing: { rows: [], total: 0 } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('view-section-cast')).toHaveAttribute('hidden'));
  });

  it('drops a link the reader just removed, though the read plane still lists it', async () => {
    resetRemovedRelationships();
    route({
      definition: oneSection(edges()),
      sections: { outgoing: { rows: [rowDoc(1), rowDoc(2), rowDoc(3)], total: 3 } },
      // The header count is the summary's, read from the same lagging projection.
      summary: {
        counts: {
          relationships: [{ relationshipType: CAST_TYPE, direction: 'outgoing', count: 3 }],
          assets: { total: 0, byType: [] },
        },
      },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('relationship-row-rel-2')).toBeInTheDocument());
    expect(screen.getByTestId('relationship-count-cast')).toHaveTextContent('3');

    // What the unlink button records: the row's id, and the count it lowers.
    act(() => {
      markRelationshipRemoved('rel-2');
      recordLinkRemoval(ENTITY_ID, CAST_TYPE, 'outgoing', 3);
    });

    expect(screen.queryByTestId('relationship-row-rel-2')).not.toBeInTheDocument();
    expect(screen.getByTestId('relationship-row-rel-1')).toBeInTheDocument();
    expect(screen.getByTestId('relationship-count-cast')).toHaveTextContent('2');
    resetRemovedRelationships();
    resetRecentRemovals();
  });

  it('keeps an empty section on the page by default', async () => {
    route({
      definition: oneSection(edges()),
      sections: { outgoing: { rows: [], total: 0 } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('relationship-empty-cast')).toBeInTheDocument());
    expect(screen.getByTestId('view-section-cast')).not.toHaveAttribute('hidden');
  });
});

// Authored table columns (`relationshipProfile.tableColumns`)

describe('authored table columns', () => {
  const START: ViewTableColumn = {
    source: 'target',
    fields: ['startTime', 'startAt'],
    label: 'Start',
  };
  const END: ViewTableColumn = { source: 'target', fields: ['endTime', 'endAt'], label: 'End' };
  const LENGTH: ViewTableColumn = {
    source: 'length',
    fields: ['startTime', 'startAt'],
    endFields: ['endTime', 'endAt'],
  };
  const appearances = (overrides: Partial<ViewSectionDefinition> = {}) =>
    castTable({
      relationshipProfile: {
        relationshipType: CAST_TYPE,
        tableColumns: [
          { source: 'type' },
          START,
          END,
          LENGTH,
          { source: 'edge', fields: ['role'] },
        ],
      },
      ...overrides,
    });
  const interview = (index: number, fields: Record<string, unknown>, extra = {}) =>
    rowDoc(index, {
      title: `Interview ${index}`,
      counterpart: { entityTypeId: 'interview', fields, ...extra },
    });
  const headers = () =>
    within(screen.getByTestId('relationship-table-cast'))
      .getAllByRole('columnheader')
      .map((header) => header.textContent);

  it('asks the read for exactly the fields its columns name, once each', async () => {
    route({ definition: oneSection(appearances()), sections: { outgoing: { rows: [] } } });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(sectionUrls().length).toBeGreaterThan(0));
    expect(paramsOf(sectionUrls()[0]).get('targetFields')).toBe('startTime,startAt,endTime,endAt');
  });

  it('asks for no fields when no column reads the linked entity', async () => {
    route({
      definition: oneSection(
        castTable({ relationshipProfile: { relationshipType: CAST_TYPE, edgeFields: ['role'] } })
      ),
      sections: { outgoing: { rows: [] } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(sectionUrls().length).toBeGreaterThan(0));
    expect(paramsOf(sectionUrls()[0]).has('targetFields')).toBe(false);
  });

  it('draws one start, end and length for a table that mixes types', async () => {
    route({
      definition: oneSection(appearances()),
      sections: {
        outgoing: {
          rows: [
            interview(1, { startTime: '00:40:48.512', endTime: '00:44:47.681' }),
            rowDoc(2, {
              title: 'Stocks rally',
              counterpart: {
                entityTypeId: 'story',
                fields: { startAt: '2026-12-11T19:00:00Z', endAt: '2026-12-11T21:05:00Z' },
              },
              metadata: { role: 'guest' },
            }),
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('relationship-cell-rel-1-startTime')).toHaveTextContent('40:48')
    );
    expect(headers()).toEqual([
      'VIEW_RENDERER.RELATIONSHIP_COLUMN_NAME',
      'VIEW_RENDERER.RELATIONSHIP_COLUMN_TYPE',
      'Start',
      'End',
      'VIEW_RENDERER.RELATIONSHIP_COLUMN_LENGTH',
      'Role',
    ]);
    expect(screen.getByTestId('relationship-cell-rel-1-endTime')).toHaveTextContent('44:47');
    // 3 minutes 59 seconds between two positions in one programme.
    expect(screen.getByTestId('relationship-cell-rel-1-length').textContent).toMatch(/3.*59/);
    // The story's start is an instant, in the same column: a date AND a time of day, so
    // a story that starts and ends the same evening does not show one day twice. Its
    // length is two hours five.
    const storyStart = screen.getByTestId('relationship-cell-rel-2-startTime').textContent ?? '';
    const storyEnd = screen.getByTestId('relationship-cell-rel-2-endTime').textContent ?? '';
    expect(storyStart).toMatch(/2026/);
    expect(storyStart).toMatch(/\d{1,2}:\d{2}/);
    expect(storyEnd).not.toBe(storyStart);
    expect(screen.getByTestId('relationship-cell-rel-2-length').textContent).toMatch(/2.*5/);
    expect(screen.getByTestId('relationship-cell-rel-1-role')).toHaveTextContent('\u2014');
    expect(screen.getByTestId('relationship-cell-rel-2-role')).toHaveTextContent('guest');
  });

  it('leaves the type column out while every loaded row is one type', async () => {
    route({
      definition: oneSection(appearances()),
      sections: {
        outgoing: {
          rows: [
            interview(1, { startTime: '00:01:00', endTime: '00:02:00' }),
            interview(2, { startTime: '00:03:00', endTime: '00:04:00' }),
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('relationship-cell-rel-1-startTime')).toBeInTheDocument()
    );
    expect(screen.queryByTestId('relationship-column-type')).not.toBeInTheDocument();
    // Nor a column no row fills: neither row carries a role.
    expect(screen.queryByTestId('relationship-column-role')).not.toBeInTheDocument();
  });

  it('keeps every authored column when hideEmptyFields is off', async () => {
    route({
      definition: oneSection(appearances({ hideEmptyFields: false })),
      sections: { outgoing: { rows: [interview(1, {})] } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('relationship-column-type')).toBeInTheDocument());
    expect(screen.getByTestId('relationship-column-length')).toBeInTheDocument();
    expect(screen.getByTestId('relationship-cell-rel-1-length')).toHaveTextContent('\u2014');
  });

  it('opens the programme at an interview start from the Start cell, not from under the name', async () => {
    route({
      definition: oneSection(appearances()),
      sections: {
        outgoing: {
          rows: [
            interview(
              1,
              { startTime: '00:40:48.512', endTime: '00:44:47.681' },
              {
                thumbnailAssetId: 'asset-9',
                primaryAssetEdge: {
                  relationshipType: 'contains-interview',
                  startTime: '00:40:48.512',
                  endTime: '00:44:47.681',
                },
              }
            ),
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    const cell = await screen.findByTestId('relationship-cell-rel-1-startTime');
    expect(within(cell).getByRole('link')).toHaveAttribute('href', '/assets/asset-9');
    expect(screen.queryByTestId('relationship-interview-range-rel-1')).not.toBeInTheDocument();
  });

  it('keeps the range under the name on a table with no time column', async () => {
    route({
      definition: oneSection(
        castTable({ relationshipProfile: { relationshipType: CAST_TYPE, edgeFields: ['role'] } })
      ),
      sections: {
        outgoing: {
          rows: [
            interview(
              1,
              {},
              {
                thumbnailAssetId: 'asset-9',
                primaryAssetEdge: {
                  relationshipType: 'contains-interview',
                  startTime: '00:40:48.512',
                  endTime: '00:44:47.681',
                },
              }
            ),
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    expect(await screen.findByTestId('relationship-interview-range-rel-1')).toBeInTheDocument();
  });

  it('draws a column of mixed short and long values as text, never half as pills', async () => {
    route({
      definition: oneSection(appearances()),
      sections: {
        outgoing: {
          rows: [
            { ...interview(1, { startTime: '00:01:00' }), metadata: { role: 'host' } },
            {
              ...interview(2, { startTime: '00:02:00' }),
              metadata: { role: 'partner and Democratic strategist' },
            },
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    const short = await screen.findByTestId('relationship-cell-rel-1-role');
    const long = screen.getByTestId('relationship-cell-rel-2-role');
    expect(short).toHaveTextContent('host');
    // Same element shape in both cells: a pill in one and a sentence in the other is the
    // same fact drawn two ways.
    expect(short.firstElementChild?.className).toBe(long.firstElementChild?.className);
  });

  it('shows the whole name instead of cutting it at 22 characters', async () => {
    route({
      definition: oneSection(appearances()),
      sections: {
        outgoing: {
          rows: [
            rowDoc(1, { title: 'Democratic strategy with Kristen Hawn and the swing states' }),
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    const link = await screen.findByTestId('relationship-row-rel-1');
    expect(link.className).not.toContain('truncate');
    expect(link.className).not.toContain('max-w-[22ch]');
  });
});

// What a new reader tripped on: a time that did not look playable, a bare dash, three
// columns off the edge of a phone, and one label said three times.

describe('the table reads without its header row, and its time plays', () => {
  const START: ViewTableColumn = { source: 'target', fields: ['startTime'], label: 'Start' };
  const ROLE: ViewTableColumn = { source: 'edge', fields: ['role'], label: 'Role' };
  const table = castTable({
    hideEmptyFields: false,
    relationshipProfile: { relationshipType: CAST_TYPE, tableColumns: [START, ROLE] },
  });
  const interviewRow = rowDoc(1, {
    counterpart: {
      entityTypeId: 'interview',
      fields: { startTime: '00:40:48.512' },
      thumbnailAssetId: 'asset-9',
      primaryAssetEdge: { relationshipType: 'contains-interview', startTime: '00:40:48.512' },
    },
  });

  it('puts each value’s header on its cell, and marks a cell with nothing to say', async () => {
    route({ definition: oneSection(table), sections: { outgoing: { rows: [interviewRow] } } });
    renderRoute();
    await awaitRenderer();

    // The narrow layout draws no header row: it shows `data-label` in front of the value
    // and leaves a `data-absent` cell out.
    const start = await screen.findByTestId('relationship-cell-rel-1-startTime');
    expect(start).toHaveAttribute('data-label', 'Start');
    expect(start).toHaveAttribute('data-absent', 'false');
    const role = screen.getByTestId('relationship-cell-rel-1-role');
    expect(role).toHaveAttribute('data-label', 'Role');
    expect(role).toHaveAttribute('data-absent', 'true');
  });

  it('says in words what an empty cell means', async () => {
    route({ definition: oneSection(table), sections: { outgoing: { rows: [interviewRow] } } });
    renderRoute();
    await awaitRenderer();

    const role = await screen.findByTestId('relationship-cell-rel-1-role');
    expect(role).toHaveTextContent('VIEW_RENDERER.RELATIONSHIP_VALUE_ABSENT');
    expect(within(role).getByTitle('VIEW_RENDERER.RELATIONSHIP_VALUE_ABSENT')).toBeInTheDocument();
  });

  it('draws a start time as a link that says where it opens', async () => {
    route({ definition: oneSection(table), sections: { outgoing: { rows: [interviewRow] } } });
    renderRoute();
    await awaitRenderer();

    const link = within(await screen.findByTestId('relationship-cell-rel-1-startTime')).getByRole(
      'link'
    );
    expect(link).toHaveAttribute('title', 'INTERVIEW_TIMING.OPEN_AT:40:48');
    // Accent, like the name: as muted text it read as a number, not something to press.
    expect(link.className).toContain('text-accent');
    expect(link.querySelector('svg')).not.toBeNull();
  });

  it('draws the end time as text: there is nothing to play from where it is over', async () => {
    const END: ViewTableColumn = { source: 'target', fields: ['endTime'], label: 'End' };
    const timed = rowDoc(1, {
      counterpart: {
        entityTypeId: 'interview',
        fields: { startTime: '00:40:48.512', endTime: '00:44:47.681' },
        thumbnailAssetId: 'asset-9',
        primaryAssetEdge: {
          relationshipType: 'contains-interview',
          startTime: '00:40:48.512',
          endTime: '00:44:47.681',
        },
      },
    });
    route({
      definition: oneSection(
        castTable({
          relationshipProfile: { relationshipType: CAST_TYPE, tableColumns: [START, END] },
        })
      ),
      sections: { outgoing: { rows: [timed] } },
    });
    renderRoute();
    await awaitRenderer();

    const end = await screen.findByTestId('relationship-cell-rel-1-endTime');
    expect(end).toHaveTextContent('44:47');
    expect(within(end).queryByRole('link')).toBeNull();
    expect(
      within(screen.getByTestId('relationship-cell-rel-1-startTime')).getByRole('link')
    ).toBeInTheDocument();
  });
});

describe('a group with one member left on the page', () => {
  const OTHER_TYPE = 'portrays';
  const grouped = (): ViewDefinitionBody =>
    body({
      groups: [{ id: 'appearances', label: 'Appearances', chipLabel: 'Appearances' }],
      sections: [
        castTable({ placement: { group: 'appearances' } }),
        {
          id: 'portrays',
          component: 'relationship-list',
          label: 'Portrays',
          hideWhenEmpty: true,
          placement: { group: 'appearances' },
          relationshipProfile: { relationshipType: OTHER_TYPE },
        },
      ],
    });
  const answer = (rowsByType: Record<string, unknown[]>) => (url: string) => {
    const rows = rowsByType[paramsOf(url).get('relationshipType') ?? ''] ?? [];
    return Promise.resolve({
      data: { items: rows, pagination: { nextCursor: null, hasMore: false, pageSize: 25 } },
      meta: { summary: { total: rows.length } },
    });
  };

  it('does not draw the group label above the one heading it would repeat', async () => {
    route({ definition: grouped(), sectionHandler: answer({ [CAST_TYPE]: [rowDoc(1)] }) });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('view-group-band-appearances')).toHaveAttribute(
        'data-collapsed',
        'true'
      )
    );
    const band = screen.getByTestId('view-group-band-appearances');
    // Off the screen, still in the tree: the jump chip's target and the group's name.
    expect(band.className).toBe('sr-only');
    expect(band).toHaveTextContent('Appearances');
    expect(screen.getByTestId('view-group-appearances')).not.toHaveAttribute('hidden');
  });

  it('draws the label while two members are on the page', async () => {
    route({
      definition: grouped(),
      sectionHandler: answer({
        [CAST_TYPE]: [rowDoc(1)],
        [OTHER_TYPE]: [rowDoc(2, { relationshipType: OTHER_TYPE })],
      }),
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('relationship-row-rel-1')).toBeInTheDocument());
    const band = screen.getByTestId('view-group-band-appearances');
    expect(band).toHaveAttribute('data-collapsed', 'false');
    expect(band.className).not.toContain('sr-only');
  });
});
