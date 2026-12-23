/**
 * The `segment-bar` component and the `tiles` renderer, RENDERED through the route.
 *
 * The harness (mocks, row fixture, route stub) is the one `relationshipSections.test.tsx`
 * uses, with one addition: `entity` overrides the page entity's payload, which the segment
 * bar needs to tell a timed interview page (segments are play links) from any other page.
 *
 * Original header of the shared harness, kept for what it says about the fixtures:
 *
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
import type { ViewDefinitionBody, ViewSectionDefinition } from '../types';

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
  /** Overrides on the page entity's own payload. */
  entity?: Record<string, unknown>;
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
        ...(options.entity ?? {}),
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

/** A one-section definition, so nothing needs the lazy observer driven. */
function oneSection(section: ViewSectionDefinition): ViewDefinitionBody {
  return body({ sections: [section] });
}

beforeEach(() => {
  vi.clearAllMocks();
  installDriveableObserver();
  resetRelationshipSectionWarnings();
});

// segment-bar

describe('the segment-bar component', () => {
  const bar = (overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition => ({
    id: 'people',
    component: 'segment-bar',
    label: 'People',
    relationshipProfile: { relationshipType: CAST_TYPE },
    ...overrides,
  });

  const timed = (index: number, start: unknown, end: unknown, entityId?: string) =>
    rowDoc(index, { metadata: { startTime: start, endTime: end }, entityId });

  it('draws one track per counterpart and one segment per link, on one shared scale', async () => {
    route({
      definition: oneSection(bar()),
      sections: {
        outgoing: {
          rows: [
            timed(1, '00:01:00', '00:02:00', 'ent-a'),
            timed(2, '00:03:00', '00:05:00', 'ent-b'),
            // The same counterpart again: a second segment on the SAME track.
            timed(3, '00:04:00', '00:05:00', 'ent-a'),
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('segment-bar-people')).toBeInTheDocument());

    // Two counterparts, two tracks; the first counterpart's track holds two segments.
    expect(screen.getByTestId('segment-bar-track-rel-1')).toBeInTheDocument();
    expect(screen.getByTestId('segment-bar-track-rel-2')).toBeInTheDocument();
    expect(screen.queryByTestId('segment-bar-track-rel-3')).not.toBeInTheDocument();
    expect(
      within(screen.getByTestId('segment-bar-lane-rel-1')).getAllByTestId(/^segment-bar-segment-/)
    ).toHaveLength(2);

    // The scale runs from the earliest start (60s) to the latest end (300s): 240s.
    const first = screen.getByTestId('segment-bar-segment-rel-1');
    expect(first.style.left).toBe('0%');
    expect(first.style.width).toBe('25%');
    const second = screen.getByTestId('segment-bar-segment-rel-2');
    expect(second.style.left).toBe('50%');
    expect(second.style.width).toBe('50%');
    expect(screen.getByTestId('segment-bar-axis-people')).toHaveTextContent('01:00');
    expect(screen.getByTestId('segment-bar-axis-people')).toHaveTextContent('05:00');
  });

  it('labels each track with a link to its counterpart and names each segment', async () => {
    route({
      definition: oneSection(bar()),
      sections: { outgoing: { rows: [timed(1, '00:01:00', '00:02:00')] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('segment-bar-label-rel-1')).toBeInTheDocument());

    expect(screen.getByTestId('segment-bar-label-rel-1')).toHaveAttribute(
      'href',
      '/metadata/entities/ent-c1'
    );
    expect(screen.getByTestId('segment-bar-label-rel-1')).toHaveTextContent('Person 1');
    const segment = screen.getByTestId('segment-bar-segment-rel-1');
    expect(segment.getAttribute('aria-label')).toContain('Person 1');
    expect(segment.getAttribute('aria-label')).toContain('01:00,02:00');
    // Not a timed interview page: a labelled mark, never a link that goes nowhere.
    expect(segment.tagName).toBe('SPAN');
    expect(segment).toHaveAttribute('role', 'img');
  });

  it('makes a segment a link into the programme hour on a timed interview page', async () => {
    route({
      definition: oneSection(bar()),
      entity: {
        entityTypeId: 'interview',
        primaryAssetId: 'asset-9',
        primaryAssetEdge: {
          relationshipId: 'rel-hour',
          relationshipType: 'contains-interview',
          startTime: '00:00:10',
          endTime: '00:10:00',
        },
      },
      sections: { outgoing: { rows: [timed(1, 60, 120)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('segment-bar-segment-rel-1')).toBeInTheDocument()
    );
    // The entity lands after the rows may have; wait for the link form.
    await waitFor(() => expect(screen.getByTestId('segment-bar-segment-rel-1').tagName).toBe('A'));
    expect(screen.getByTestId('segment-bar-segment-rel-1')).toHaveAttribute(
      'href',
      '/assets/asset-9'
    );
  });

  it('lists a link with no usable range under the bar instead of dropping it', async () => {
    route({
      definition: oneSection(bar()),
      sections: {
        outgoing: {
          rows: [
            timed(1, '00:01:00', '00:02:00'),
            rowDoc(2, { metadata: {} }),
            timed(3, '00:05:00', '00:05:00'),
            timed(4, 'not a time', '00:06:00'),
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('segment-bar-people')).toBeInTheDocument());

    expect(screen.getByTestId('segment-bar-segment-rel-1')).toBeInTheDocument();
    const unplaced = screen.getByTestId('segment-bar-unplaced-people');
    expect(unplaced).toHaveTextContent('3');
    for (const id of ['rel-2', 'rel-3', 'rel-4']) {
      expect(within(unplaced).getByTestId(`segment-bar-unplaced-link-${id}`)).toHaveAttribute(
        'href',
        `/metadata/entities/ent-c${id.slice(-1)}`
      );
      expect(screen.queryByTestId(`segment-bar-segment-${id}`)).not.toBeInTheDocument();
    }
  });

  it('reads the range from the bound startField and endField', async () => {
    route({
      definition: oneSection(bar({ bindings: { startField: 'from', endField: 'to' } })),
      sections: {
        outgoing: { rows: [rowDoc(1, { metadata: { from: '10', to: '20', startTime: 1 } })] },
      },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('segment-bar-segment-rel-1')).toBeInTheDocument()
    );
    expect(screen.queryByTestId('segment-bar-unplaced-people')).not.toBeInTheDocument();
  });

  it('requests the preview size and offers View all when more links exist', async () => {
    route({
      definition: oneSection(
        bar({ relationshipProfile: { relationshipType: CAST_TYPE, previewSize: 2 } })
      ),
      sections: {
        outgoing: {
          rows: [
            timed(1, '00:00:01', '00:00:02'),
            timed(2, '00:00:03', '00:00:04'),
            timed(3, '00:00:05', '00:00:06'),
          ],
        },
      },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('relationship-footer-people')).toBeInTheDocument()
    );

    expect(paramsOf(sectionUrls()[0]).get('pageSize')).toBe('2');
    expect(screen.queryByTestId('segment-bar-segment-rel-3')).not.toBeInTheDocument();
    expect(screen.getByTestId('relationship-view-all-people')).toBeInTheDocument();
  });

  it('is the designed empty state when the relationship has no links', async () => {
    route({ definition: oneSection(bar()), sections: { outgoing: { rows: [] } } });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('relationship-empty-people')).toBeInTheDocument()
    );
    expect(screen.queryByTestId('segment-bar-people')).not.toBeInTheDocument();
  });

  it('takes a bar with no links off the page when hideWhenEmpty is on', async () => {
    route({
      definition: oneSection(bar({ hideWhenEmpty: true })),
      sections: { outgoing: { rows: [] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('view-section-people')).toHaveAttribute('hidden')
    );
  });

  it('is the not-bound state with no relationship profile', async () => {
    route({ definition: oneSection(bar({ relationshipProfile: undefined })) });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('relationship-unbound-people')).toBeInTheDocument()
    );
  });

  it('holds a skeleton, not the empty state, while the read is in flight', async () => {
    const held = deferred<unknown>();
    route({ definition: oneSection(bar()), sectionHandler: () => held.promise });
    renderRoute();
    await awaitRenderer();
    await settleEverythingElse();

    expect(screen.getByTestId('relationship-pending-people')).toBeInTheDocument();
    expect(screen.queryByTestId('relationship-empty-people')).not.toBeInTheDocument();
    expect(screen.queryByTestId('segment-bar-people')).not.toBeInTheDocument();
  });
});

// tiles

describe('the tiles renderer', () => {
  const tiles = (previewSize?: number): ViewSectionDefinition => ({
    id: 'related',
    component: 'relationship-list',
    label: 'Related',
    relationshipProfile: {
      relationshipType: CAST_TYPE,
      renderer: 'tiles',
      ...(previewSize ? { previewSize } : {}),
    },
  });

  it('renders one linked tile per row in the dense tiles grid, not a card or a row', async () => {
    const withSubtitle = rowDoc(1, { thumbnail: 'https://img.example/p1.jpg' });
    Object.assign(withSubtitle.counterpart, { subtitle: 'Anchor' });
    route({
      definition: oneSection(tiles()),
      sections: { outgoing: { rows: [withSubtitle, rowDoc(2)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('relationship-tile-rel-1')).toBeInTheDocument());

    const grid = screen.getByTestId('relationship-tiles-related');
    expect(grid.tagName).toBe('UL');
    expect(grid.className).toContain(SKELETON_GRIDS.relationshipTiles.className);
    expect(screen.getByTestId('relationship-tile-rel-1')).toHaveAttribute(
      'href',
      '/metadata/entities/ent-c1'
    );
    expect(screen.getByTestId('relationship-tile-rel-1')).toHaveTextContent('Person 1');
    expect(screen.getByTestId('relationship-tile-subtitle-rel-1')).toHaveTextContent('Anchor');
    // Art when the counterpart has some; the type-tinted monogram when it has none.
    expect(screen.getByTestId('relationship-tile-art-rel-1')).toHaveAttribute(
      'src',
      'https://img.example/p1.jpg'
    );
    expect(screen.getByTestId('relationship-tile-monogram-rel-2')).toBeInTheDocument();
    expect(screen.queryByTestId('relationship-tile-subtitle-rel-2')).not.toBeInTheDocument();
    expect(screen.queryByTestId('relationship-card-rel-1')).not.toBeInTheDocument();
    expect(screen.queryByTestId('relationship-row-rel-1')).not.toBeInTheDocument();
  });

  it('previews twelve by default and honours an authored previewSize', async () => {
    route({
      definition: oneSection(tiles()),
      sections: { outgoing: { rows: [rowDoc(1)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(sectionUrls().length).toBeGreaterThan(0));
    expect(paramsOf(sectionUrls()[0]).get('pageSize')).toBe('12');
    expect(sectionSkeletonItemsHeight(tiles())).toBe(3 * 104);
    expect(sectionSkeletonItemsHeight(tiles(4))).toBe(104);
  });

  it('is the designed empty state with no rows', async () => {
    route({ definition: oneSection(tiles()), sections: { outgoing: { rows: [] } } });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('relationship-empty-related')).toBeInTheDocument()
    );
    expect(screen.queryByTestId('relationship-tiles-related')).not.toBeInTheDocument();
  });
});
