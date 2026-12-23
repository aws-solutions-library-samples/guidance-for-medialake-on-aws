/**
 * The asset sections, RENDERED.
 *
 * Integration rather than unit: `assetSectionModel.test.ts` already pins the algebra, so
 * what is worth asserting here is the DOM and the NETWORK it produces — which params each
 * chip issues, whether the count on screen precedes the list, whether a tile is a real
 * anchor with a real `href`, and whether the four states are actually distinguishable.
 *
 * Real QueryClient, real hooks, real registry. Only the HTTP layer, the logger, i18n and
 * the router's `Link` are stubbed.
 *
 * Three harness properties the rows below depend on, so they are stated once:
 *
 * - **the router mock INTERPOLATES `params`**, so `href` is the real resolved path
 *   (`/assets/ast-1`) and not the route pattern. Asserting a pattern would pass for a
 *   link pointing at nothing;
 * - **the section fixture honours `pageSize` AND the filters**, slicing and filtering its
 *   row list the way the server does. Without that, "the rendered tile count is the
 *   requested preview size" would be a property of this file rather than of the component;
 * - **the section fixture records the exact param sets it was called with**, because the
 *   claims here are "exactly one read" and "NO `assetType` param", and `.some(...)` over a
 *   request list can prove neither.
 *
 * **Every fixture is ENVELOPED** (`{data, meta}`), because `json_response` always wraps —
 * a bare fixture would pin a wire contract that does not exist.
 */

import { SKELETON_GRIDS } from '../sectionSkeletons';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  cardPlayerIds,
  getActiveCardPlayerActions,
  __resetActiveCardPlayerForTests,
} from '@/shared/components/cards/media/activeCardPlayer';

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
 * The router's `Link`, with `params` INTERPOLATED into `to` and `search` SERIALIZED.
 *
 * `to="/assets/$assetId"` + `params={{assetId: 'ast-1'}}` has to become
 * `href="/assets/ast-1"`, because the claim under test is that a tile deep-links to the
 * bespoke asset detail screen — and a mock rendering the raw pattern would be satisfied by
 * a link to `$assetId`, which goes nowhere.
 *
 * `search` has to reach the href for the same reason. It used to fall into `...rest` and
 * land on the `<a>` as a stray attribute, so a row's SEEK OFFSET was invisible to every
 * assertion here: the mock reported `/assets/ast-1` whether or not the component asked to
 * open the asset at 5:34, which is precisely the fact the appearance rows exist to carry.
 * A mock that silently drops half the destination cannot answer "does this link point at
 * the right moment".
 */
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    to,
    params,
    search,
    children,
    ...rest
  }: {
    to: string;
    params?: Record<string, string>;
    search?: Record<string, unknown>;
    children: React.ReactNode;
  }) => {
    const path = Object.entries(params ?? {}).reduce(
      (acc, [key, value]) => acc.replace(`$${key}`, String(value)),
      to
    );
    // Insertion order, which is the order the component wrote the keys in — the real
    // router is stable for a given call too, so pinning it in assertions is fair.
    const qs = new URLSearchParams(
      Object.entries(search ?? {})
        .filter(([, value]) => value !== undefined)
        .map(([key, value]) => [key, String(value)])
    ).toString();
    return (
      <a href={qs === '' ? path : `${path}?${qs}`} {...rest}>
        {children}
      </a>
    );
  },
}));

vi.mock('../../components/LegacyEntityDetail', () => ({
  LegacyEntityDetail: ({ entityId }: { entityId: string }) => (
    <div data-testid="legacy-fallback">{entityId}</div>
  ),
}));

import { EntityViewRoute } from '../EntityViewRoute';
import { resetAssetSectionWarnings } from '../assets/assetSectionModel';
import {
  ASSET_GALLERY_CHROME,
  ASSET_TABLE_CHROME,
  ASSET_TABLE_ROW_HEIGHT,
  resetSectionSkeletonWarnings,
  sectionSkeletonHeight,
  sectionSkeletonItemsHeight,
} from '../sectionSkeletons';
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
import type { ViewDefinitionBody, ViewSavedFilter, ViewSectionDefinition } from '../types';

// Fixtures

/** One asset-section row, camelCase like the route emits it. */
function rowDoc(
  index: number,
  overrides: {
    title?: string | null;
    thumbnail?: string | null;
    assetType?: string | null;
    tombstone?: boolean;
    relationshipType?: string;
    assetId?: string;
    createdAt?: string | null;
    tags?: string;
    /** The EDGE's metadata blob — where an appearance's position lives. */
    metadata?: Record<string, unknown>;
  } = {}
) {
  return {
    relationshipId: `rel-${index}`,
    assetId: overrides.assetId ?? `ast-${index}`,
    relationshipType: overrides.relationshipType ?? 'hasPhoto',
    display: {
      title: overrides.title === undefined ? `STAGE_A_${index}` : overrides.title,
      thumbnail: overrides.thumbnail ?? null,
      assetType: overrides.assetType === undefined ? 'image' : overrides.assetType,
      tombstone: overrides.tombstone ?? false,
    },
    predicates: overrides.tags === undefined ? {} : { tags: overrides.tags },
    metadata: overrides.metadata ?? {},
    createdAt: overrides.createdAt === undefined ? '2026-01-02T00:00:00Z' : overrides.createdAt,
  };
}

/** How the fixture answers one asset-section request. */
interface SectionAnswer {
  /** The whole row list. The fixture slices it by the REQUESTED pageSize. */
  rows: Array<ReturnType<typeof rowDoc>>;
  /** `meta.summary.total` — the whole section, independent of the page. */
  total?: number;
}

/** The params one recorded asset-section request carried. */
interface RecordedParams {
  assetType: string | null;
  predicates: string | null;
  pageSize: string | null;
}

interface RouteOptions {
  definition: ViewDefinitionBody;
  summary?: Partial<ContextSummary>;
  /** Rows for an UNFILTERED read. */
  rows?: Array<ReturnType<typeof rowDoc>>;
  total?: number;
  /** Rows per `assetType` value. A missing key answers empty. */
  byAssetType?: Record<string, SectionAnswer>;
  /** Rows per serialised `predicates` value. A missing key answers empty. */
  byPredicates?: Record<string, SectionAnswer>;
  /** Replaces the section handler outright (deferred reads, errors). */
  sectionHandler?: (url: string) => Promise<unknown>;
  entityTypeId?: string;
}

function paramsOf(url: string): URLSearchParams {
  return new URLSearchParams(url.includes('?') ? url.slice(url.indexOf('?') + 1) : '');
}

/**
 * A promise whose settling the test controls.
 *
 * "The count is on screen while the read is unsettled" is only assertable against a read
 * that is genuinely unsettled — an already-resolved query cannot discriminate it.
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
 * For asserting an ABSENCE at a specific moment: proving something does not arrive needs a
 * point in time after which it would have.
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
          summaryDoc({ entityType: options.entityTypeId ?? 'location', ...(options.summary ?? {}) })
        )
      );
    }
    if (url === 'entities/types') {
      return Promise.resolve(
        entityTypes([{ id: options.entityTypeId ?? 'location', displayName: 'Location' }])
      );
    }
    if (url === 'entities/relationship-types') {
      return Promise.resolve(
        envelope({ items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 0 } })
      );
    }
    if (url.includes('/sections/assets')) {
      if (options.sectionHandler) return options.sectionHandler(url);
      const params = paramsOf(url);
      const assetType = params.get('assetType');
      const predicates = params.get('predicates');
      // The server applies BOTH filters, so the fixture does too — otherwise "selecting a
      // chip changes what is on screen" would be a property of this file.
      let answer: SectionAnswer;
      if (predicates !== null) {
        answer = options.byPredicates?.[predicates] ?? { rows: [] };
      } else if (assetType !== null) {
        answer = options.byAssetType?.[assetType] ?? { rows: [] };
      } else {
        answer = { rows: options.rows ?? [], total: options.total };
      }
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
        entityTypeId: options.entityTypeId ?? 'location',
        name: 'Stage A',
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

/** Every asset-section URL requested so far, in order. */
const sectionUrls = (): string[] =>
  mockGet.mock.calls
    .map(([url]) => url as string)
    .filter((url) => url.includes('/sections/assets'));

/**
 * The EXACT param list every asset-section request carried, in order.
 *
 * `.some(...)` over a request list cannot prove a request was not made, and cannot prove
 * which request came first — four stories running, that shape is how a false green ships.
 * Every claim of the form "exactly one read" or "no `assetType` param" compares this whole
 * array.
 */
const sectionParams = (): RecordedParams[] =>
  sectionUrls().map((url) => {
    const params = paramsOf(url);
    return {
      assetType: params.get('assetType'),
      predicates: params.get('predicates'),
      pageSize: params.get('pageSize'),
    };
  });

/** The asset-navigation telemetry payloads emitted so far. */
const assetNavigations = () =>
  mockLogger.info.mock.calls
    .filter(([message]) => String(message).includes('asset navigation'))
    .map(([, payload]) => payload as Record<string, unknown>);

/** A one-section definition, so nothing needs the lazy observer driven. */
function oneSection(section: ViewSectionDefinition): ViewDefinitionBody {
  return body({ entityTypeId: 'location', sections: [section] });
}

const gallery = (overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition => ({
  id: 'assets',
  component: 'asset-gallery',
  label: 'Assets',
  ...overrides,
});

const table = (overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition => ({
  id: 'assets',
  component: 'asset-table',
  label: 'Assets',
  ...overrides,
});

/** A summary whose asset counts include a bucket NO chip names. */
function assetCounts(
  total: number,
  byType: Array<{ assetType: string; count: number }>
): Partial<ContextSummary> {
  return { counts: { relationships: [], assets: { total, byType } } };
}

beforeEach(() => {
  vi.clearAllMocks();
  installDriveableObserver();
  resetAssetSectionWarnings();
  resetSectionSkeletonWarnings();
  // Module-level store — a pin left over from a playback-suppression test would
  // otherwise leak into the next test's navigation assertions.
  __resetActiveCardPlayerForTests();
});

// The fixed type chips

describe('the fixed type-filter chips', () => {
  it('renders all five, always, in ASSET_TYPE_CHIPS order', async () => {
    route({ definition: oneSection(gallery()), rows: [rowDoc(1)] });
    renderRoute();
    await awaitRenderer();

    const chips = await waitFor(() => {
      const found = screen.getAllByTestId(/^asset-chip-assets-/);
      expect(found).toHaveLength(5);
      return found;
    });
    expect(chips.map((chip) => chip.getAttribute('data-testid'))).toEqual([
      'asset-chip-assets-all',
      'asset-chip-assets-video',
      'asset-chip-assets-audio',
      'asset-chip-assets-image',
      'asset-chip-assets-document',
    ]);
  });

  /**
   * The load-bearing count row. The fixture carries a `caption` bucket precisely so a
   * SUMMING implementation of `all` produces 16 rather than 24 and this row goes red.
   */
  it('renders the summary-borne count on each chip, with `all` as the TOTAL not a sum', async () => {
    route({
      definition: oneSection(gallery()),
      summary: assetCounts(24, [
        { assetType: 'image', count: 12 },
        { assetType: 'video', count: 4 },
        { assetType: 'caption', count: 5 },
      ]),
      rows: [rowDoc(1)],
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('asset-chip-count-assets-all')).toHaveTextContent('24')
    );
    expect(screen.getByTestId('asset-chip-count-assets-image')).toHaveTextContent('12');
    expect(screen.getByTestId('asset-chip-count-assets-video')).toHaveTextContent('4');
    // The four visible chips sum to 16 — the caption bucket is why `all` is not a sum.
    expect(screen.getByTestId('asset-chip-count-assets-all')).not.toHaveTextContent('16');
  });

  it('a type with no byType row renders 0 and stays ENABLED', async () => {
    route({
      definition: oneSection(gallery()),
      summary: assetCounts(12, [{ assetType: 'image', count: 12 }]),
      rows: [rowDoc(1)],
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('asset-chip-count-assets-audio')).toHaveTextContent('0')
    );
    // A disabled control is a dead end: clicking it must be possible, so the reader gets
    // the honest empty state rather than nothing.
    expect(screen.getByTestId('asset-chip-assets-audio')).not.toBeDisabled();
  });

  it('renders countless chips before the summary lands, with no crash', async () => {
    const summaryRead = deferred<unknown>();
    route({ definition: oneSection(gallery()), rows: [rowDoc(1)] });
    const withHeldSummary = mockGet.getMockImplementation()!;
    mockGet.mockImplementation((url: string) =>
      url.endsWith('/context-summary') ? summaryRead.promise : withHeldSummary(url)
    );
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getAllByTestId(/^asset-chip-assets-/)).toHaveLength(5));
    await settleEverythingElse();
    // Countless: no badge on any chip, and no count line.
    expect(screen.queryAllByTestId(/^asset-chip-count-assets-/)).toHaveLength(0);
    expect(screen.queryByTestId('asset-count-assets')).not.toBeInTheDocument();
    // …and the rows arrived anyway, so the section is not gated on the summary.
    expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument();
  });
});

// Chip → request

describe('a chip selection becomes request params', () => {
  /**
   * Both halves asserted against the EXACT param list: `all` must send NO `assetType` key
   * at all (an `assetType=` would term-match the empty string and silently return
   * nothing), and the first read is the one that has to be right.
   */
  it('opens with exactly ONE read carrying no assetType and no predicates', async () => {
    route({ definition: oneSection(gallery()), rows: [rowDoc(1)] });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());
    await settleEverythingElse();
    expect(sectionParams()).toEqual([{ assetType: null, predicates: null, pageSize: '4' }]);
  });

  it('selecting a type chip issues exactly one further read carrying that assetType', async () => {
    route({
      definition: oneSection(gallery()),
      rows: [rowDoc(1)],
      byAssetType: { video: { rows: [rowDoc(9, { assetType: 'video' })] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());

    await userEvent.click(screen.getByTestId('asset-chip-assets-video'));

    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-9')).toBeInTheDocument());
    await settleEverythingElse();
    expect(sectionParams()).toEqual([
      { assetType: null, predicates: null, pageSize: '4' },
      { assetType: 'video', predicates: null, pageSize: '4' },
    ]);
  });

  /**
   * `all` sends NO `assetType` KEY — asserted as an absence over the whole request list,
   * because `assetType=` would term-match the empty string on
   * `asset_display.asset_type` and return a silent, indistinguishable empty page.
   *
   * Returning to `all` costs no request: each filter combination is its own cache entry
   * and the section read is fresh for 30s, which is what makes flipping back instant. So
   * the request list stays at two, and the unfiltered tile is back on screen from that
   * first entry.
   */
  it('sends no assetType key for `all`, and flipping back is served from its own cache entry', async () => {
    route({
      definition: oneSection(gallery()),
      rows: [rowDoc(1)],
      byAssetType: { video: { rows: [rowDoc(9, { assetType: 'video' })] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());

    await userEvent.click(screen.getByTestId('asset-chip-assets-video'));
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-9')).toBeInTheDocument());
    await userEvent.click(screen.getByTestId('asset-chip-assets-all'));
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());
    await settleEverythingElse();

    // Exactly two reads, in this order, and the `all` one carries no key at all.
    expect(sectionParams()).toEqual([
      { assetType: null, predicates: null, pageSize: '4' },
      { assetType: 'video', predicates: null, pageSize: '4' },
    ]);
    // Belt and braces on the ABSENCE: no request ever carried an empty assetType.
    expect(sectionUrls().filter((url) => /[?&]assetType=(&|$)/.test(url))).toEqual([]);
    // …and the named chip really did send one, so the absence above is meaningful.
    expect(sectionUrls().filter((url) => url.includes('assetType=video'))).toHaveLength(1);
  });

  /**
   * `bindings.assetType` is the section's DEFAULT state, and `groupCounts.
   * sectionPrimaryCount` reads it for the jump-chip badge — so the section has to open on
   * that chip, or the badge and the count line disagree from the first paint, which is
   * exactly the disagreement the spec says only a reader's chip change may create.
   */
  it('opens on the chip bindings.assetType pins, and its FIRST read carries that type', async () => {
    route({
      definition: oneSection(gallery({ bindings: { assetType: 'video' } })),
      summary: assetCounts(24, [
        { assetType: 'image', count: 12 },
        { assetType: 'video', count: 4 },
      ]),
      byAssetType: { video: { rows: [rowDoc(9, { assetType: 'video' })], total: 4 } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-9')).toBeInTheDocument());
    // The FIRST request, not merely some request: opening on `all` and correcting itself
    // would be two reads and a flash of the wrong list.
    expect(sectionParams()).toEqual([{ assetType: 'video', predicates: null, pageSize: '4' }]);
    expect(screen.getByTestId('asset-chip-assets-video')).toHaveAttribute('aria-current', 'true');
    expect(screen.getByTestId('asset-chip-assets-all')).not.toHaveAttribute('aria-current');
    // The count line reads the pinned type. The BADGE reads `counts.assets.total` — what the
    // section can reach — so the two describe different things and neither goes stale.
    expect(screen.getByTestId('asset-count-assets')).toHaveTextContent('4');
  });
});

// One single-select group, so `aria-current` rather than five toggles

describe('the chip row is one single-select group', () => {
  const PHOTOS: ViewSavedFilter = { label: 'Photos', predicate: { field: 'tags', value: 'photo' } };

  /**
   * The row is a single-select BY CONSTRUCTION (`setTypeChip` clears the saved filter,
   * `setSavedFilter` resets the type), so `aria-pressed` was telling a reader these are five
   * independent pressable states when pressing one RELEASES the others. `JumpBar` is the
   * in-repo precedent for one-active-in-a-group and uses `aria-current`.
   *
   * Asserted as an exact absence over the WHOLE row, both halves, because "the active one is
   * marked" is satisfied by a row that also marks everything else.
   */
  it('marks exactly one chip with aria-current and carries no aria-pressed anywhere', async () => {
    route({
      definition: oneSection(gallery({ savedFilters: [PHOTOS] })),
      rows: [rowDoc(1)],
      byAssetType: { image: { rows: [rowDoc(2)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('asset-chip-assets-all')).toHaveAttribute('aria-current', 'true')
    );

    const rowChips = () =>
      within(screen.getByTestId('asset-filters-assets')).getAllByRole('button');
    // 5 fixed + 1 authored, and NOT ONE of them is a toggle.
    expect(rowChips()).toHaveLength(6);
    expect(rowChips().filter((chip) => chip.hasAttribute('aria-pressed'))).toHaveLength(0);
    expect(rowChips().filter((chip) => chip.hasAttribute('aria-current'))).toHaveLength(1);

    await userEvent.click(screen.getByTestId('asset-chip-assets-image'));
    await waitFor(() =>
      expect(screen.getByTestId('asset-chip-assets-image')).toHaveAttribute('aria-current', 'true')
    );
    expect(rowChips().filter((chip) => chip.hasAttribute('aria-current'))).toHaveLength(1);
    expect(screen.getByTestId('asset-chip-assets-all')).not.toHaveAttribute('aria-current');
  });

  /**
   * A SAVED filter active used to leave every type chip reporting `aria-pressed="false"`,
   * including `all` even though the hook's `type` was `'all'` — so the group reported no state
   * at all rather than its actual one. Now the saved chip carries the group's state.
   */
  it('moves aria-current to the saved chip, so the group always reports its state', async () => {
    route({
      definition: oneSection(gallery({ savedFilters: [PHOTOS] })),
      rows: [rowDoc(1)],
      byPredicates: { '{"tags":"photo"}': { rows: [rowDoc(7)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());

    await userEvent.click(screen.getByTestId('asset-saved-filter-assets-0'));
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-7')).toBeInTheDocument());

    expect(screen.getByTestId('asset-saved-filter-assets-0')).toHaveAttribute(
      'aria-current',
      'true'
    );
    expect(
      within(screen.getByTestId('asset-filters-assets'))
        .getAllByRole('button')
        .filter((chip) => chip.hasAttribute('aria-current'))
    ).toHaveLength(1);
  });

  /**
   * The un-press is gone from BOTH halves, which is the consistency the old row lacked: a
   * saved chip toggled off and a type chip did not, under the same role. Clicking the active
   * chip re-selects it and issues nothing new (its own cache entry is fresh); the group's
   * release is the `all` chip, which the design guarantees is on screen.
   */
  it('clicking the ACTIVE saved chip does not release it — `all` is the release', async () => {
    route({
      definition: oneSection(gallery({ savedFilters: [PHOTOS] })),
      rows: [rowDoc(1)],
      byPredicates: { '{"tags":"photo"}': { rows: [rowDoc(7)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());
    await userEvent.click(screen.getByTestId('asset-saved-filter-assets-0'));
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-7')).toBeInTheDocument());

    await userEvent.click(screen.getByTestId('asset-saved-filter-assets-0'));
    await settleEverythingElse();

    // Still the filtered list, still the filtered chip — a no-op re-selection.
    expect(screen.getByTestId('asset-tile-rel-7')).toBeInTheDocument();
    expect(screen.getByTestId('asset-saved-filter-assets-0')).toHaveAttribute(
      'aria-current',
      'true'
    );
    expect(sectionParams()).toEqual([
      { assetType: null, predicates: null, pageSize: '4' },
      { assetType: null, predicates: '{"tags":"photo"}', pageSize: '4' },
    ]);

    // …and `all` does release it, from the same state.
    await userEvent.click(screen.getByTestId('asset-chip-assets-all'));
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());
    expect(screen.getByTestId('asset-chip-assets-all')).toHaveAttribute('aria-current', 'true');
    expect(screen.getByTestId('asset-saved-filter-assets-0')).not.toHaveAttribute('aria-current');
  });

  /** The row holds more than type filters, so its accessible name may not say otherwise. */
  it('names the row for what it holds, not for types alone', async () => {
    route({ definition: oneSection(gallery({ savedFilters: [PHOTOS] })), rows: [rowDoc(1)] });
    renderRoute();
    await awaitRenderer();
    const row = await waitFor(() => screen.getByTestId('asset-filters-assets'));
    expect(row).toHaveAttribute('aria-label', 'VIEW_RENDERER.ASSET_FILTERS_LABEL');
  });
});

// Saved-filter chips

describe('saved-filter chips', () => {
  const PHOTOS: ViewSavedFilter = {
    label: 'Photos',
    predicate: { field: 'tags', value: 'photo' },
  };

  it('renders an authored chip and issues its predicate as a single-key object', async () => {
    route({
      definition: oneSection(gallery({ savedFilters: [PHOTOS] })),
      rows: [rowDoc(1)],
      byPredicates: { '{"tags":"photo"}': { rows: [rowDoc(7, { tags: 'photo' })] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('asset-saved-filter-assets-0')).toHaveTextContent('Photos')
    );

    await userEvent.click(screen.getByTestId('asset-saved-filter-assets-0'));

    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-7')).toBeInTheDocument());
    expect(sectionParams()[1]).toEqual({
      assetType: null,
      predicates: '{"tags":"photo"}',
      pageSize: '4',
    });
  });

  /**
   * Both halves, because the merged form is the silent-empty bug: merged into `predicates`
   * the `assetType` becomes a term on `predicates.assetType`, and the alias map is
   * `type` → `asset_type`, never `assetType`, so it matches nothing.
   */
  it("puts a chip's own assetType on the PARAM and NOT inside predicates", async () => {
    route({
      definition: oneSection(
        gallery({
          savedFilters: [
            {
              label: 'Floorplans',
              assetType: 'document',
              predicate: { field: 'tags', value: 'plan' },
            },
          ],
        })
      ),
      rows: [rowDoc(1)],
      byPredicates: { '{"tags":"plan"}': { rows: [rowDoc(8, { assetType: 'document' })] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('asset-saved-filter-assets-0')).toBeInTheDocument()
    );

    await userEvent.click(screen.getByTestId('asset-saved-filter-assets-0'));
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-8')).toBeInTheDocument());

    const params = sectionParams()[1];
    expect(params.assetType).toBe('document');
    expect(params.predicates).toBe('{"tags":"plan"}');
    expect(JSON.parse(params.predicates as string)).not.toHaveProperty('assetType');
  });

  /**
   * A valueless predicate serialises to `{}`, which the route reads as NO filter — so the
   * chip would render the UNFILTERED list while claiming to be filtered. Refused, with the
   * refusal visible as an absent chip plus one warning.
   */
  it('REFUSES a valueless chip — it does not render, and it warns once', async () => {
    route({
      definition: oneSection(
        gallery({ savedFilters: [{ label: 'Approved', predicate: { field: 'status' } }] })
      ),
      rows: [rowDoc(1)],
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());

    expect(screen.queryByTestId('asset-saved-filter-assets-0')).not.toBeInTheDocument();
    // No divider either — there is nothing to divide from.
    expect(screen.queryByTestId('asset-filters-divider-assets')).not.toBeInTheDocument();
    expect(
      mockLogger.warn.mock.calls.filter(([message]) => String(message).includes('refused'))
    ).toHaveLength(1);
  });

  it.each([
    ['an array', ['a', 'b']],
    ['an object', { nested: 1 }],
    ['null', null],
  ])(
    'REFUSES a chip whose value is %s, which parse_predicates would 400 on',
    async (_label, value) => {
      route({
        definition: oneSection(
          gallery({ savedFilters: [{ label: 'Bad', predicate: { field: 'tags', value } }] })
        ),
        rows: [rowDoc(1)],
      });
      renderRoute();
      await awaitRenderer();
      await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());
      expect(screen.queryByTestId('asset-saved-filter-assets-0')).not.toBeInTheDocument();
    }
  );

  /**
   * Countless on purpose: `counts.assets` is exactly `total` + `byType`, so no
   * summary-borne number describes a predicate, and `groupCounts` forbids fetching one.
   * Asserted beside a fixed chip that DOES carry a count, so "no counts anywhere" cannot
   * satisfy it.
   */
  it('renders saved-filter chips with NO count, beside fixed chips that have one', async () => {
    route({
      definition: oneSection(gallery({ savedFilters: [PHOTOS] })),
      summary: assetCounts(24, [{ assetType: 'image', count: 12 }]),
      rows: [rowDoc(1)],
    });
    renderRoute();
    await awaitRenderer();

    const chip = await waitFor(() => screen.getByTestId('asset-saved-filter-assets-0'));
    expect(chip).toHaveTextContent('Photos');
    expect(chip.textContent?.replace('Photos', '')).toBe('');
    // The neighbour proves counts are being rendered at all in this tree.
    expect(screen.getByTestId('asset-chip-count-assets-image')).toHaveTextContent('12');
  });
});

// Single active filter across BOTH rows

describe('the active filter is single across both chip rows', () => {
  const PHOTOS: ViewSavedFilter = { label: 'Photos', predicate: { field: 'tags', value: 'photo' } };

  it('selecting a saved filter RESETS the type row to `all` and drops the type param', async () => {
    route({
      definition: oneSection(gallery({ savedFilters: [PHOTOS] })),
      rows: [rowDoc(1)],
      byAssetType: { video: { rows: [rowDoc(9, { assetType: 'video' })] } },
      byPredicates: { '{"tags":"photo"}': { rows: [rowDoc(7)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());

    await userEvent.click(screen.getByTestId('asset-chip-assets-video'));
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-9')).toBeInTheDocument());
    await userEvent.click(screen.getByTestId('asset-saved-filter-assets-0'));
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-7')).toBeInTheDocument());

    // The third request carries the predicate and NOT the video type.
    expect(sectionParams()[2]).toEqual({
      assetType: null,
      predicates: '{"tags":"photo"}',
      pageSize: '4',
    });
    // …and the group's state has moved to the saved chip: no type chip claims it.
    expect(screen.getByTestId('asset-chip-assets-video')).not.toHaveAttribute('aria-current');
    expect(screen.getByTestId('asset-chip-assets-all')).not.toHaveAttribute('aria-current');
    expect(screen.getByTestId('asset-saved-filter-assets-0')).toHaveAttribute(
      'aria-current',
      'true'
    );
  });

  it('selecting a type chip CLEARS the saved filter and drops its predicates', async () => {
    route({
      definition: oneSection(gallery({ savedFilters: [PHOTOS] })),
      rows: [rowDoc(1)],
      byAssetType: { audio: { rows: [rowDoc(5, { assetType: 'audio' })] } },
      byPredicates: { '{"tags":"photo"}': { rows: [rowDoc(7)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());

    await userEvent.click(screen.getByTestId('asset-saved-filter-assets-0'));
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-7')).toBeInTheDocument());
    await userEvent.click(screen.getByTestId('asset-chip-assets-audio'));
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-5')).toBeInTheDocument());

    expect(sectionParams()[2]).toEqual({
      assetType: 'audio',
      predicates: null,
      pageSize: '4',
    });
    expect(screen.getByTestId('asset-saved-filter-assets-0')).not.toHaveAttribute('aria-current');
    expect(screen.getByTestId('asset-chip-assets-audio')).toHaveAttribute('aria-current', 'true');
  });
});

// PreviewSize on the wire

describe('previewSize reaches the request as pageSize', () => {
  const rows = Array.from({ length: 12 }, (_, index) => rowDoc(index + 1));

  it('a gallery requests 4 and renders 4 by default', async () => {
    route({ definition: oneSection(gallery()), rows, total: 12 });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(4));
    expect(sectionParams()[0].pageSize).toBe('4');
  });

  it('a table requests 6 and renders 6 by default', async () => {
    route({ definition: oneSection(table()), rows, total: 12 });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getAllByTestId(/^asset-table-row-rel-/)).toHaveLength(6));
    expect(sectionParams()[0].pageSize).toBe('6');
  });

  it('bindings.previewSize overrides the default', async () => {
    route({ definition: oneSection(gallery({ bindings: { previewSize: 3 } })), rows, total: 12 });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(3));
    expect(sectionParams()[0].pageSize).toBe('3');
  });

  it('a previewSize above the section pageSize is capped to it', async () => {
    route({
      definition: oneSection(gallery({ bindings: { previewSize: 40, pageSize: 5 } })),
      rows,
      total: 12,
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(5));
    expect(sectionParams()[0].pageSize).toBe('5');
  });

  /**
   * The request `pageSize` is the thing that would have killed the section:
   * `parse_page_size` raises a 400 above 100 rather than clamping, so an uncapped author
   * value is a dead section on page open. Asserted on the OUTGOING param, not on a model
   * return value.
   *
   * **The signal moved in the fix pass.** `previewSizeOf` now clamps at the route
   * maximum, so the bound bites at the ONE reader of `previewSize` — which is what also
   * bounds the RESERVED HEIGHT, the half `assetPreviewSize` could never reach. So this
   * definition reports the clamp rather than the section-`pageSize` cap: one signal, one
   * bound, and the placeholder is no longer a 25,067px reservation for 100 tiles.
   */
  it('a previewSize above 100 is clamped to 100, so neither the request nor the height can run away', async () => {
    route({
      definition: oneSection(gallery({ bindings: { previewSize: 500, pageSize: 500 } })),
      rows,
      total: 12,
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(12));
    expect(sectionParams()[0].pageSize).toBe('100');
    expect(Number(sectionParams()[0].pageSize)).toBeLessThanOrEqual(100);
    // Exactly one signal, and it names the bound that bit.
    const capWarnings = mockLogger.warn.mock.calls.filter(([message]) =>
      /clamped|capped/.test(String(message))
    );
    expect(capWarnings).toHaveLength(1);
    expect(String(capWarnings[0][0])).toContain('exceeds the route maximum');
    // The reserved height is bounded by the same clamp — 50 narrow-tier rows, not 250.
    expect(sectionSkeletonHeight(gallery({ bindings: { previewSize: 500, pageSize: 500 } }))).toBe(
      50 * 200 + ASSET_GALLERY_CHROME
    );
  });
});

// The count line, and it precedes the list

describe('the count line', () => {
  /**
   * The AC clause, asserted with the section read DEFERRED — the only state in which
   * "before" means anything. The count is summary-borne, the tiles are query-borne.
   */
  it('renders the summary-borne count while the section query is still deferred', async () => {
    const tiles = deferred<unknown>();
    route({
      definition: oneSection(gallery()),
      summary: assetCounts(24, [{ assetType: 'image', count: 12 }]),
      sectionHandler: () => tiles.promise,
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('asset-count-assets')).toHaveTextContent('24'));
    // Nothing has been listed yet — the count did not wait for it.
    expect(sectionParams()).toHaveLength(1);
    expect(screen.queryAllByTestId(/^asset-tile-rel-/)).toHaveLength(0);
    expect(screen.getByTestId('asset-pending-assets')).toBeInTheDocument();

    tiles.resolve({
      data: {
        items: [rowDoc(1)],
        pagination: { nextCursor: null, hasMore: false, pageSize: 4 },
      },
      meta: { summary: { total: 24 } },
    });
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());
    // The count did not move when the tiles arrived: it was never query-borne.
    expect(screen.getByTestId('asset-count-assets')).toHaveTextContent('24');
  });

  it('follows the ACTIVE chip', async () => {
    route({
      definition: oneSection(gallery()),
      summary: assetCounts(24, [
        { assetType: 'image', count: 12 },
        { assetType: 'video', count: 4 },
      ]),
      rows: [rowDoc(1)],
      byAssetType: { video: { rows: [rowDoc(9, { assetType: 'video' })] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-count-assets')).toHaveTextContent('24'));

    await userEvent.click(screen.getByTestId('asset-chip-assets-video'));
    await waitFor(() => expect(screen.getByTestId('asset-count-assets')).toHaveTextContent('4'));
  });

  it('names the kind under a chip, so the line is not a second total', async () => {
    route({
      definition: oneSection(gallery()),
      summary: assetCounts(24, [{ assetType: 'video', count: 4 }]),
      rows: [rowDoc(1)],
      byAssetType: { video: { rows: [rowDoc(9, { assetType: 'video' })] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('asset-count-assets')).not.toHaveTextContent('ASSET_COUNT_VIDEO')
    );
    await userEvent.click(screen.getByTestId('asset-chip-assets-video'));
    await waitFor(() =>
      expect(screen.getByTestId('asset-count-assets')).toHaveTextContent(
        'VIEW_RENDERER.ASSET_COUNT_VIDEO:4'
      )
    );
    await userEvent.click(screen.getByTestId('asset-chip-assets-all'));
    await waitFor(() =>
      expect(screen.getByTestId('asset-count-assets')).not.toHaveTextContent('ASSET_COUNT_VIDEO')
    );
  });

  it('goes COUNTLESS under a saved filter, because nothing can produce that number', async () => {
    route({
      definition: oneSection(
        gallery({
          savedFilters: [{ label: 'Photos', predicate: { field: 'tags', value: 'photo' } }],
        })
      ),
      summary: assetCounts(24, [{ assetType: 'image', count: 12 }]),
      rows: [rowDoc(1)],
      byPredicates: { '{"tags":"photo"}': { rows: [rowDoc(7)] } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-count-assets')).toHaveTextContent('24'));

    await userEvent.click(screen.getByTestId('asset-saved-filter-assets-0'));
    await waitFor(() => expect(screen.queryByTestId('asset-count-assets')).not.toBeInTheDocument());
  });

  it('renders a real zero rather than suppressing it', async () => {
    route({ definition: oneSection(gallery()), summary: assetCounts(0, []), rows: [] });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-count-assets')).toHaveTextContent('0'));
  });
});

// The footer

describe('"N of M · View all ›"', () => {
  const rows = Array.from({ length: 12 }, (_, index) => rowDoc(index + 1));

  it('renders with N loaded of M total when the section overflows its preview', async () => {
    route({ definition: oneSection(gallery()), rows, total: 40 });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(screen.getByTestId('asset-footer-count-assets')).toHaveTextContent('4,40')
    );
    expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(4);
  });

  it('renders no footer when the whole section fits in the preview', async () => {
    route({ definition: oneSection(gallery()), rows: rows.slice(0, 3), total: 3 });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(3));
    expect(screen.queryByTestId('asset-footer-assets')).not.toBeInTheDocument();
  });

  it('expanding re-reads at the section pageSize, in place', async () => {
    route({
      definition: oneSection(gallery({ bindings: { pageSize: 10 } })),
      rows,
      total: 40,
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-view-all-assets')).toBeInTheDocument());
    expect(sectionParams()[0].pageSize).toBe('4');

    await userEvent.click(screen.getByTestId('asset-view-all-assets'));

    await waitFor(() => expect(sectionParams()).toHaveLength(2));
    expect(sectionParams()[1].pageSize).toBe('10');
    await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(10));
    // One expansion is all there is: no infinite-query hook exists for this endpoint.
    expect(screen.queryByTestId('asset-view-all-assets')).not.toBeInTheDocument();
  });

  /**
   * The `placeholderData` row. Asserted WHILE the second
   * read is unsettled, which is the only window in which the claim exists: `pageSize` is
   * part of the query key, so expanding creates a new query with no data of its own and
   * without a placeholder the tiles go to `[]`, `total` to `0`, and the footer the reader
   * just clicked deletes itself.
   */
  it('keeps the loaded tiles and the footer on screen while the expand is in flight', async () => {
    const expanded = deferred<unknown>();
    let call = 0;
    route({
      definition: oneSection(gallery({ bindings: { pageSize: 10 } })),
      sectionHandler: () => {
        call += 1;
        if (call === 1) {
          return Promise.resolve({
            data: {
              items: rows.slice(0, 4),
              pagination: { nextCursor: null, hasMore: true, pageSize: 4 },
            },
            meta: { summary: { total: 40 } },
          });
        }
        return expanded.promise;
      },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-view-all-assets')).toBeInTheDocument());

    await userEvent.click(screen.getByTestId('asset-view-all-assets'));
    await waitFor(() => expect(sectionParams()).toHaveLength(2));

    // Mid-expand: the four tiles are still there and so is the footer that produced the
    // click. `queryAll` so a blanked grid fails on the COUNT rather than on a lookup.
    expect(screen.queryAllByTestId(/^asset-tile-rel-/)).toHaveLength(4);
    expect(screen.getByTestId('asset-footer-assets')).toBeInTheDocument();
    expect(screen.getByTestId('asset-footer-count-assets')).toHaveTextContent('4,40');
    expect(screen.queryByTestId('asset-empty-assets')).not.toBeInTheDocument();
    expect(screen.queryByTestId('asset-pending-assets')).not.toBeInTheDocument();

    expanded.resolve({
      data: {
        items: rows.slice(0, 10),
        pagination: { nextCursor: null, hasMore: true, pageSize: 10 },
      },
      meta: { summary: { total: 40 } },
    });
    await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(10));
  });

  /**
   * The same claim with a SAVED FILTER active, which is the case the scalar-identity
   * comparison gets wrong: `predicates` is an object param, and the previous key's object
   * is never the same instance as the current key's, so an identity-only comparison reads
   * every saved-filter expand as a FILTER change, drops the placeholder, and blanks the
   * section exactly as if there were no placeholder at all.
   */
  it('keeps the tiles and the footer during an expand while a saved filter is active', async () => {
    const expanded = deferred<unknown>();
    let filteredCalls = 0;
    route({
      definition: oneSection(
        gallery({
          bindings: { pageSize: 10 },
          savedFilters: [{ label: 'Photos', predicate: { field: 'tags', value: 'photo' } }],
        })
      ),
      sectionHandler: (url) => {
        const params = paramsOf(url);
        if (params.get('predicates') === null) {
          return Promise.resolve({
            data: {
              items: rows.slice(0, 4),
              pagination: { nextCursor: null, hasMore: true, pageSize: 4 },
            },
            meta: { summary: { total: 40 } },
          });
        }
        filteredCalls += 1;
        if (filteredCalls === 1) {
          return Promise.resolve({
            data: {
              items: rows.slice(0, 4),
              pagination: { nextCursor: null, hasMore: true, pageSize: 4 },
            },
            meta: { summary: { total: 40 } },
          });
        }
        return expanded.promise;
      },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(4));

    await userEvent.click(screen.getByTestId('asset-saved-filter-assets-0'));
    await waitFor(() => expect(screen.getByTestId('asset-view-all-assets')).toBeInTheDocument());
    await userEvent.click(screen.getByTestId('asset-view-all-assets'));
    await waitFor(() => expect(sectionParams()).toHaveLength(3));

    // Mid-expand, under a filter: the tiles and the footer are still on screen.
    expect(screen.queryAllByTestId(/^asset-tile-rel-/)).toHaveLength(4);
    expect(screen.getByTestId('asset-footer-count-assets')).toHaveTextContent('4,40');
    // The expand differed in pageSize ALONE — the predicate is identical.
    expect(sectionParams()[1]).toEqual({
      assetType: null,
      predicates: '{"tags":"photo"}',
      pageSize: '4',
    });
    expect(sectionParams()[2]).toEqual({
      assetType: null,
      predicates: '{"tags":"photo"}',
      pageSize: '10',
    });

    expanded.resolve({
      data: {
        items: rows.slice(0, 10),
        pagination: { nextCursor: null, hasMore: true, pageSize: 10 },
      },
      meta: { summary: { total: 40 } },
    });
    await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(10));
  });

  /**
   * The SCOPING half. A chip change is a different `assetType`, therefore different rows,
   * and painting the previous chip's tiles under a new chip shows stale data under the wrong label — so the
   * placeholder must NOT hold across it.
   */
  it('a chip change does NOT keep the previous tiles', async () => {
    const filtered = deferred<unknown>();
    route({
      definition: oneSection(gallery()),
      sectionHandler: (url) => {
        if (paramsOf(url).get('assetType') === null) {
          return Promise.resolve({
            data: {
              items: rows.slice(0, 4),
              pagination: { nextCursor: null, hasMore: true, pageSize: 4 },
            },
            meta: { summary: { total: 40 } },
          });
        }
        return filtered.promise;
      },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(4));

    await userEvent.click(screen.getByTestId('asset-chip-assets-video'));
    await waitFor(() => expect(sectionParams()).toHaveLength(2));

    // The unfiltered tiles are GONE while the filtered read is in flight — they are not
    // this chip's rows and must not be painted under it.
    expect(screen.queryAllByTestId(/^asset-tile-rel-/)).toHaveLength(0);
    expect(screen.getByTestId('asset-pending-assets')).toBeInTheDocument();

    filtered.resolve({
      data: {
        items: [rowDoc(9, { assetType: 'video' })],
        pagination: { nextCursor: null, hasMore: false, pageSize: 4 },
      },
      meta: { summary: { total: 1 } },
    });
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-9')).toBeInTheDocument());
  });
});

// Navigation

describe('every tile and row deep-links to the asset detail screen', () => {
  it('a gallery tile is an anchor with the resolved asset href', async () => {
    route({ definition: oneSection(gallery()), rows: [rowDoc(1, { assetId: 'ast-42' })] });
    renderRoute();
    await awaitRenderer();

    const tile = await waitFor(() => screen.getByTestId('asset-card-rel-1'));
    expect(tile.tagName).toBe('A');
    expect(tile).toHaveAttribute('href', '/assets/ast-42');
  });

  it('a table row anchor lives in the FIRST CELL, with the resolved href', async () => {
    route({ definition: oneSection(table()), rows: [rowDoc(1, { assetId: 'ast-42' })] });
    renderRoute();
    await awaitRenderer();

    const link = await waitFor(() => screen.getByTestId('asset-row-rel-1'));
    expect(link.tagName).toBe('A');
    expect(link).toHaveAttribute('href', '/assets/ast-42');
    // An `<a>` cannot wrap a `<tr>`, so the anchor is inside the name cell.
    expect(link.closest('td')).not.toBeNull();
    expect(screen.getByTestId('asset-table-row-rel-1').tagName).toBe('TR');
  });

  /**
   * The EDGE's offset becomes the asset route's `?t=` deep link.
   *
   * This is what makes a repeated asset legible. The section is one row per edge, so a
   * person who speaks eleven times in one programme is eleven rows of the SAME asset —
   * which reads as a duplication bug until each row points at its own moment.
   */
  it('carries the edge startTime into the href as ?t= seconds', async () => {
    route({
      definition: oneSection(gallery()),
      rows: [rowDoc(1, { assetId: 'ast-42', metadata: { startTime: '00:05:34.182' } })],
    });
    renderRoute();
    await awaitRenderer();

    const tile = await waitFor(() => screen.getByTestId('asset-card-rel-1'));
    expect(tile).toHaveAttribute('href', '/assets/ast-42?t=334.182');
  });

  it('adds ?te= only alongside a start, and only when it is above it', async () => {
    route({
      definition: oneSection(table()),
      rows: [
        rowDoc(1, { assetId: 'ast-1', metadata: { startTime: 10, endTime: 25 } }),
        // An end at or below the start is dropped: the asset route ignores such a `te`,
        // so emitting it would be a parameter that silently does nothing.
        rowDoc(2, { assetId: 'ast-2', metadata: { startTime: 10, endTime: 10 } }),
        // An end with NO start cannot be expressed at all.
        rowDoc(3, { assetId: 'ast-3', metadata: { endTime: 25 } }),
      ],
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('asset-row-rel-1')).toBeInTheDocument());
    expect(screen.getByTestId('asset-row-rel-1')).toHaveAttribute(
      'href',
      '/assets/ast-1?t=10&te=25'
    );
    expect(screen.getByTestId('asset-row-rel-2')).toHaveAttribute('href', '/assets/ast-2?t=10');
    expect(screen.getByTestId('asset-row-rel-3')).toHaveAttribute('href', '/assets/ast-3');
  });

  /**
   * An untimed row's URL is byte-identical to what it was before the seek existed —
   * `search` is `undefined` rather than `{}`, so no stray `?` appears.
   */
  it('leaves an untimed row and an unreadable time as a bare asset href', async () => {
    route({
      definition: oneSection(table()),
      rows: [
        rowDoc(1, { assetId: 'ast-1' }),
        rowDoc(2, { assetId: 'ast-2', metadata: { startTime: 'not a timecode' } }),
        rowDoc(3, { assetId: 'ast-3', metadata: { startTime: -5 } }),
      ],
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('asset-row-rel-1')).toBeInTheDocument());
    for (const index of [1, 2, 3]) {
      expect(screen.getByTestId(`asset-row-rel-${index}`)).toHaveAttribute(
        'href',
        `/assets/ast-${index}`
      );
    }
  });

  it('fires trackAssetNavigation with the assetId in an assetId-named field', async () => {
    route({ definition: oneSection(gallery()), rows: [rowDoc(1, { assetId: 'ast-42' })] });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-card-rel-1')).toBeInTheDocument());

    await userEvent.click(screen.getByTestId('asset-card-rel-1'));

    expect(assetNavigations()).toHaveLength(1);
    expect(assetNavigations()[0]).toEqual(
      expect.objectContaining({
        fromEntityId: ENTITY_ID,
        assetId: 'ast-42',
        via: 'asset-card',
        relationshipType: 'hasPhoto',
      })
    );
    // It is NOT the entity-shaped pivot signal: an assetId in `toEntityId` is a lie.
    expect(assetNavigations()[0]).not.toHaveProperty('toEntityId');
    expect(
      mockLogger.info.mock.calls.filter(([message]) => String(message).includes('pivot navigation'))
    ).toHaveLength(0);
  });

  /**
   * THE BUG THIS PINS (live report): a linked-asset tile's own video player is a
   * pooled Omakase engine, exactly like the one `/assets` arms — but `/assets`'
   * `AssetCard` navigates through `CardRoot`'s OWN `onPress`, suppressed by
   * `useCardPlayerIsPlayingForItem` while playing. A tile here has NO `onPress` at
   * all: the tile sits INSIDE `AssetLink`'s anchor (see the module doc), so the
   * anchor's own click is the thing that actually navigates, and it read no
   * playback state — hitting play on a video tile navigated to the asset detail
   * page instead of just playing it.
   */
  describe('a plain click while this tile is playing', () => {
    it('does not navigate', async () => {
      route({ definition: oneSection(gallery()), rows: [rowDoc(1, { assetId: 'ast-42' })] });
      renderRoute();
      await awaitRenderer();
      const link = await waitFor(() => screen.getByTestId('asset-card-rel-1'));

      act(() => {
        getActiveCardPlayerActions().pin(cardPlayerIds.video('ast-42'));
      });
      await userEvent.click(link);

      expect(assetNavigations()).toHaveLength(0);
    });

    it('suppresses when the playing engine is the AUDIO renderer for this asset', async () => {
      // A tile renders video OR audio depending on the asset, and the anchor does
      // not know which — it must recognise its own player either way.
      route({ definition: oneSection(gallery()), rows: [rowDoc(1, { assetId: 'ast-42' })] });
      renderRoute();
      await awaitRenderer();
      const link = await waitFor(() => screen.getByTestId('asset-card-rel-1'));

      act(() => {
        getActiveCardPlayerActions().pin(cardPlayerIds.audio('ast-42'));
      });
      await userEvent.click(link);

      expect(assetNavigations()).toHaveLength(0);
    });

    it('navigates normally once playback stops', async () => {
      route({ definition: oneSection(gallery()), rows: [rowDoc(1, { assetId: 'ast-42' })] });
      renderRoute();
      await awaitRenderer();
      const link = await waitFor(() => screen.getByTestId('asset-card-rel-1'));

      act(() => {
        getActiveCardPlayerActions().pin(cardPlayerIds.video('ast-42'));
        getActiveCardPlayerActions().unpin(cardPlayerIds.video('ast-42'));
      });
      await userEvent.click(link);

      expect(assetNavigations()).toHaveLength(1);
    });

    it('does not suppress a DIFFERENT tile while this one plays', async () => {
      route({
        definition: oneSection(gallery()),
        rows: [rowDoc(1, { assetId: 'ast-42' }), rowDoc(2, { assetId: 'ast-99' })],
      });
      renderRoute();
      await awaitRenderer();
      const other = await waitFor(() => screen.getByTestId('asset-card-rel-2'));

      // Only ast-42's video is playing; the single-slot arbiter allows exactly one.
      act(() => {
        getActiveCardPlayerActions().pin(cardPlayerIds.video('ast-42'));
      });
      await userEvent.click(other);

      expect(assetNavigations()).toHaveLength(1);
      expect(assetNavigations()[0]).toEqual(expect.objectContaining({ assetId: 'ast-99' }));
    });

    it('still navigates on a modifier click, because that is open-in-new-tab / copy-link intent', async () => {
      const user = userEvent.setup();
      route({ definition: oneSection(gallery()), rows: [rowDoc(1, { assetId: 'ast-42' })] });
      renderRoute();
      await awaitRenderer();
      const link = await waitFor(() => screen.getByTestId('asset-card-rel-1'));

      act(() => {
        getActiveCardPlayerActions().pin(cardPlayerIds.video('ast-42'));
      });
      await user.keyboard('{Meta>}');
      await user.click(link);
      await user.keyboard('{/Meta}');

      expect(assetNavigations()).toHaveLength(1);
    });
  });

  /**
   * The tombstone row, asserted BESIDE A LIVE ROW so "it is not an anchor" cannot pass by
   * there being nothing to link. `/assets/$assetId` has a loader that `ensureQueryData`s
   * the asset and an `errorComponent: DefaultNotFoundComponent`, so a link to a deleted
   * asset lands the reader on a not-found screen.
   */
  it('renders a tombstoned row as a flagged NON-anchor beside a live anchor', async () => {
    route({
      definition: oneSection(table()),
      rows: [
        rowDoc(1, { assetId: 'ast-live' }),
        rowDoc(2, { assetId: 'ast-dead', tombstone: true, title: '', assetType: '' }),
      ],
    });
    renderRoute();
    await awaitRenderer();

    const live = await waitFor(() => screen.getByTestId('asset-row-rel-1'));
    const dead = screen.getByTestId('asset-row-rel-2');
    expect(live.tagName).toBe('A');
    expect(live).toHaveAttribute('href', '/assets/ast-live');
    expect(dead.tagName).not.toBe('A');
    expect(dead).toHaveAttribute('data-tombstone', 'true');
    // The marking a screen reader can actually perceive. A class and a
    // `data-` attribute reach nothing, so this is the assertion that fails
    // if the tombstone marking is deleted.
    expect(dead).toHaveTextContent('VIEW_RENDERER.GRAPH_TOMBSTONE_ANNOUNCEMENT');
    expect(dead).not.toHaveAttribute('href');
    // The `??`-vs-`||` trap: `title: ""` renders the untitled label, not nothing.
    expect(dead).toHaveTextContent('VIEW_RENDERER.UNTITLED_ENTITY');
    // …and an empty `asset_type` says Unknown rather than leaving the cell blank.
    expect(screen.getByTestId('asset-row-type-rel-2')).toHaveTextContent(
      'VIEW_RENDERER.ASSET_TYPE_UNKNOWN'
    );
  });

  it('emits no navigation telemetry for a tombstoned tile, because it is not clickable', async () => {
    route({
      definition: oneSection(gallery()),
      rows: [rowDoc(2, { tombstone: true })],
    });
    renderRoute();
    await awaitRenderer();
    const dead = await waitFor(() => screen.getByTestId('asset-card-rel-2'));

    await userEvent.click(dead);
    expect(assetNavigations()).toHaveLength(0);
  });
});

// The four states are distinguishable

/**
 * The four states, over BOTH components.
 *
 * `AssetTableSection` was exercised by three of the 54 rendered rows and by NONE of the four
 * states, which matters beyond coverage: the branch order `isError → isEmpty → isPending` is
 * what makes the conceded `!isPending` mutation harmless, and one of its two copies was
 * rendered by no state test at all. The `it.each` runs the block over the component key, and
 * the per-component selectors below are the only difference between the two runs.
 */
const COMPONENTS = [
  ['asset-gallery', gallery, /^asset-tile-rel-/, 4] as const,
  ['asset-table', table, /^asset-table-row-rel-/, 6] as const,
];

/** A populated entity — 24 assets, of which 12 are images. The filtered states need one. */
const POPULATED = assetCounts(24, [
  { assetType: 'image', count: 12 },
  { assetType: 'video', count: 4 },
]);

describe.each(COMPONENTS)('the four states — %s', (_component, sectionOf, rowPattern) => {
  it('zero assets with NO filter renders the designed empty state, CTA-less', async () => {
    route({ definition: oneSection(sectionOf()), rows: [], total: 0 });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('asset-empty-assets')).toBeInTheDocument());
    expect(screen.queryByTestId('asset-filtered-empty-assets')).not.toBeInTheDocument();
    // No CTA: `ViewSurface`'s only asset opener writes a metadata field, and 1.14's AC
    // does not ask for one.
    expect(within(screen.getByTestId('asset-empty-assets')).queryByRole('button')).toBeNull();
  });

  /**
   * "Empty filters render honestly" — a DIFFERENT state from the above, and reachable only on
   * a POPULATED entity now: a reader looking for videos must not be told the entity has
   * no assets, and an entity that genuinely has none must not be told it has some.
   */
  it('zero assets UNDER A FILTER is its own state, naming the chip', async () => {
    route({
      definition: oneSection(sectionOf()),
      summary: POPULATED,
      rows: [rowDoc(1)],
      byAssetType: { video: { rows: [], total: 0 } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getAllByTestId(rowPattern)).toHaveLength(1));

    await userEvent.click(screen.getByTestId('asset-chip-assets-video'));

    const empty = await waitFor(() => screen.getByTestId('asset-filtered-empty-assets'));
    // Its own testid AND copy that names the active filter.
    expect(screen.queryByTestId('asset-empty-assets')).not.toBeInTheDocument();
    expect(empty).toHaveTextContent('VIEW_RENDERER.ASSET_CHIP_VIDEO');
  });

  it('the clear-filter affordance returns to `all` and shows the unfiltered list again', async () => {
    route({
      definition: oneSection(sectionOf()),
      summary: POPULATED,
      rows: [rowDoc(1)],
      byAssetType: { video: { rows: [], total: 0 } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getAllByTestId(rowPattern)).toHaveLength(1));
    await userEvent.click(screen.getByTestId('asset-chip-assets-video'));
    await waitFor(() =>
      expect(screen.getByTestId('asset-clear-filter-assets')).toBeInTheDocument()
    );

    await userEvent.click(screen.getByTestId('asset-clear-filter-assets'));

    // The empty state is gone and the unfiltered row is back — the affordance works.
    await waitFor(() => expect(screen.getAllByTestId(rowPattern)).toHaveLength(1));
    expect(screen.queryByTestId('asset-filtered-empty-assets')).not.toBeInTheDocument();
    expect(screen.getByTestId('asset-chip-assets-all')).toHaveAttribute('aria-current', 'true');
    // The state it returned to is the UNFILTERED one — its cache entry is the first read,
    // which carried no filter, and no third request was needed.
    await settleEverythingElse();
    expect(sectionParams().map((params) => params.assetType)).toEqual([null, 'video']);
  });

  it('names the SAVED FILTER in the empty copy when that is what is active', async () => {
    route({
      definition: oneSection(
        sectionOf({
          savedFilters: [{ label: 'Photos', predicate: { field: 'tags', value: 'photo' } }],
        })
      ),
      summary: POPULATED,
      rows: [rowDoc(1)],
      byPredicates: { '{"tags":"photo"}': { rows: [], total: 0 } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getAllByTestId(rowPattern)).toHaveLength(1));

    await userEvent.click(screen.getByTestId('asset-saved-filter-assets-0'));

    const empty = await waitFor(() => screen.getByTestId('asset-filtered-empty-assets'));
    expect(empty).toHaveTextContent('Photos');
  });

  it('a query error renders the section error state with a working retry', async () => {
    let call = 0;
    route({
      definition: oneSection(sectionOf()),
      sectionHandler: () => {
        call += 1;
        if (call === 1) return Promise.reject(new Error('boom'));
        return Promise.resolve({
          data: {
            items: [rowDoc(1)],
            pagination: { nextCursor: null, hasMore: false, pageSize: 4 },
          },
          meta: { summary: { total: 1 } },
        });
      },
    });
    renderRoute();
    await awaitRenderer();

    const error = await waitFor(() => screen.getByTestId('section-error'));
    // Distinguishable from both empties and from pending. The branch ORDER is what makes
    // this true — `isError` is taken before `isEmpty`, in both components.
    expect(screen.queryByTestId('asset-empty-assets')).not.toBeInTheDocument();
    expect(screen.queryByTestId('asset-filtered-empty-assets')).not.toBeInTheDocument();
    expect(screen.queryByTestId('asset-pending-assets')).not.toBeInTheDocument();

    await userEvent.click(within(error).getByRole('button'));
    await waitFor(() => expect(screen.getAllByTestId(rowPattern)).toHaveLength(1));
    expect(screen.queryByTestId('section-error')).not.toBeInTheDocument();
  });

  it('pending is its own state and is NOT drawn as an empty', async () => {
    const tiles = deferred<unknown>();
    route({ definition: oneSection(sectionOf()), sectionHandler: () => tiles.promise });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('asset-pending-assets')).toBeInTheDocument());
    await settleEverythingElse();
    expect(screen.queryByTestId('asset-empty-assets')).not.toBeInTheDocument();
    expect(screen.queryByTestId('asset-filtered-empty-assets')).not.toBeInTheDocument();
    expect(screen.queryByTestId('section-error')).not.toBeInTheDocument();

    tiles.resolve({
      data: { items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 4 } },
      meta: { summary: { total: 0 } },
    });
    // Only once the read has ANSWERED does the empty claim appear.
    await waitFor(() => expect(screen.getByTestId('asset-empty-assets')).toBeInTheDocument());
  });

  /** There is no unbound state, because every asset filter is optional. */
  it('a section with no bindings at all still reads, and draws no unbound state', async () => {
    route({ definition: oneSection(sectionOf()), rows: [rowDoc(1)] });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getAllByTestId(rowPattern)).toHaveLength(1));
    expect(sectionParams()).toHaveLength(1);
  });

  /** The chip block over both components: five chips, counts, and the request each issues. */
  it('renders all five type chips with their summary-borne counts and filters on click', async () => {
    route({
      definition: oneSection(sectionOf()),
      summary: POPULATED,
      rows: [rowDoc(1)],
      byAssetType: { video: { rows: [rowDoc(9, { assetType: 'video' })], total: 4 } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getAllByTestId(/^asset-chip-assets-/)).toHaveLength(5));
    expect(screen.getByTestId('asset-chip-count-assets-all')).toHaveTextContent('24');
    expect(screen.getByTestId('asset-chip-count-assets-audio')).toHaveTextContent('0');
    expect(screen.getByTestId('asset-count-assets')).toHaveTextContent('24');

    await userEvent.click(screen.getByTestId('asset-chip-assets-video'));
    await waitFor(() => expect(screen.getAllByTestId(rowPattern)).toHaveLength(1));
    expect(sectionParams()[1].assetType).toBe('video');
    expect(screen.getByTestId('asset-count-assets')).toHaveTextContent('4');
  });
});

// Which empty state a settled-with-nothing section draws

describe('the designed empty state wins whenever the entity has no assets at all', () => {
  /**
   * The composition no fixture in this file could previously produce, and the one the review
   * probed: a section that PINS a type on an entity with `counts.assets.total: 0`.
   *
   * `bindings.assetType` is a default, so the section is `isFiltered` from its first paint —
   * which made `AssetEmpty` dead code for every pinned section and rendered "This entity has
   * assets, but none match Video" against an entity that has none. Both halves asserted,
   * because "the designed state is present" is satisfied by a section that draws both.
   */
  it.each(COMPONENTS)(
    'a PINNED %s on an assetless entity draws the designed empty state, not the filtered one',
    async (_component, sectionOf) => {
      route({
        definition: oneSection(sectionOf({ bindings: { assetType: 'video' } })),
        summary: assetCounts(0, []),
        byAssetType: { video: { rows: [], total: 0 } },
      });
      renderRoute();
      await awaitRenderer();

      await waitFor(() => expect(screen.getByTestId('asset-empty-assets')).toBeInTheDocument());
      expect(screen.queryByTestId('asset-filtered-empty-assets')).not.toBeInTheDocument();
      // …and it really was filtered — the first read carried the pinned type, so this is not
      // passing because the pin was ignored.
      expect(sectionParams()).toHaveLength(1);
      expect(sectionParams()[0].assetType).toBe('video');
    }
  );

  /** The other side: on a POPULATED entity the same shape must draw the filtered state. */
  it.each(COMPONENTS)(
    'a PINNED %s whose type has zero rows on a POPULATED entity draws the filtered state',
    async (_component, sectionOf) => {
      route({
        definition: oneSection(sectionOf({ bindings: { assetType: 'video' } })),
        summary: assetCounts(24, [{ assetType: 'image', count: 24 }]),
        byAssetType: { video: { rows: [], total: 0 } },
      });
      renderRoute();
      await awaitRenderer();

      const empty = await waitFor(() => screen.getByTestId('asset-filtered-empty-assets'));
      expect(screen.queryByTestId('asset-empty-assets')).not.toBeInTheDocument();
      expect(empty).toHaveTextContent('VIEW_RENDERER.ASSET_CHIP_VIDEO');
      // The clear-filter escape is on screen, which is what makes the pin a default.
      expect(screen.getByTestId('asset-clear-filter-assets')).toBeInTheDocument();
    }
  );

  /**
   * The copy no longer asserts a population it has not checked. The description reads as a
   * statement about the FILTER plus the escape, so it stays true on either entity.
   */
  it('the filtered description no longer claims the entity has assets', async () => {
    route({
      definition: oneSection(gallery()),
      summary: POPULATED,
      rows: [rowDoc(1)],
      byAssetType: { video: { rows: [], total: 0 } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());
    await userEvent.click(screen.getByTestId('asset-chip-assets-video'));

    const empty = await waitFor(() => screen.getByTestId('asset-filtered-empty-assets'));
    // Both keys render, and the DESC is interpolated with the filter label — the mock echoes
    // `KEY:vars`, so the copy's own wording lives in the locale files and the assertion here
    // is that the two distinct keys are the ones drawn.
    expect(empty).toHaveTextContent('VIEW_RENDERER.ASSET_FILTERED_EMPTY:');
    expect(empty).toHaveTextContent('VIEW_RENDERER.ASSET_FILTERED_EMPTY_DESC:');
  });
});

// The tile, and what it does NOT couple to

describe('the tile anatomy', () => {
  it('renders an <img> when a thumbnail path is present', async () => {
    route({
      definition: oneSection(gallery()),
      rows: [rowDoc(1, { thumbnail: '/media/thumb/t/a/thumb.webp' })],
    });
    renderRoute();
    await awaitRenderer();

    // The tile composes the SHARED asset card, so the image is rendered by
    // `ImageRenderer` and carries no tile-specific testid. Asserted through the tile
    // root, which is still the section's own hook.
    const tile = await waitFor(() => screen.getByTestId('asset-tile-rel-1'));
    const image = tile.querySelector('img');
    expect(image).not.toBeNull();
    // The unsigned `/media/thumb/*` path goes straight into `src` — the media CloudFront
    // plane serves it from the SPA origin, which is what every other caller does.
    expect(image).toHaveAttribute('src', '/media/thumb/t/a/thumb.webp');
  });

  /**
   * The anchor announces the filename ONCE.
   *
   * It used to depend on the thumbnail being `alt=""`: the anchor's accessible name was the
   * concatenation of its contents, so a named image plus the mono name line made the link
   * announce "STAGE_A_WIDE_001, STAGE_A_WIDE_001, Has photo".
   *
   * The tile now composes the SHARED asset card, whose `ImageRenderer` sets
   * `alt={filename}` — correct on the assets grid, where the image is the only name, and
   * exactly the duplicate this guards against here. So the fix moved to the naming
   * BOUNDARY: `AssetLink` sets an explicit `aria-label`, which is reliably exposed on an
   * `<a>` and makes the inner markup irrelevant to the name. Asserted on the computed
   * accessible name rather than on `textContent`, because that is now what a reader gets.
   */
  it('announces the filename ONCE in the tile anchor', async () => {
    route({
      definition: oneSection(gallery()),
      rows: [
        rowDoc(1, {
          title: 'STAGE_A_WIDE_001',
          thumbnail: '/media/thumb/t/a/thumb.webp',
          relationshipType: 'hasPhoto',
        }),
      ],
    });
    renderRoute();
    await awaitRenderer();

    const anchor = await waitFor(() => screen.getByTestId('asset-card-rel-1'));
    const name = anchor.getAttribute('aria-label') ?? '';
    expect(name.split('STAGE_A_WIDE_001').length - 1).toBe(1);
    // The role still rides the name — this is not passing by the label being bare.
    expect(name).toContain('hasPhoto');
    // And the image really is present, so the assertion is about naming, not absence.
    expect(anchor.querySelector('img')).not.toBeNull();
  });

  it('renders the glyph ground and NO broken <img> when the thumbnail is absent', async () => {
    route({ definition: oneSection(gallery()), rows: [rowDoc(1, { thumbnail: null })] });
    renderRoute();
    await awaitRenderer();

    const tile = await waitFor(() => screen.getByTestId('asset-tile-rel-1'));
    // The guarantee is "no BROKEN image": no `<img>` element at all, rather than one
    // pointing at nothing. Deliberately NOT `queryByRole('img')` — the shared card's
    // placeholder renderers carry `role="img"` WITH a label on purpose, so an
    // img-ROLED element is the correct outcome here and asserting its absence would
    // fail the card system for doing the accessible thing.
    expect(tile.querySelector('img')).toBeNull();
    // The glyph is there in its place — the card's own placeholder renderer.
    expect(tile.querySelector('svg')).not.toBeNull();
  });

  it('renders the humanized relationshipType as an overlaid role badge, and the filename as the card title', async () => {
    route({
      definition: oneSection(gallery()),
      rows: [rowDoc(1, { title: 'STAGE_A_WIDE_001', relationshipType: 'hasFloorplan' })],
    });
    renderRoute();
    await awaitRenderer();

    // The role rides the media's overlay-center badge slot — the SAME slot and styling
    // `/assets` gives its file-type/duration badges — so a linked-asset tile reads with
    // the same anatomy: chip over the media, filename as the title below.
    const role = await waitFor(() => screen.getByTestId('asset-tile-role-rel-1'));
    expect(role).toHaveTextContent('Has floorplan');
    expect(role).not.toHaveTextContent('hasFloorplan');
    // The filename is the shared card's OWN label (the `/assets` title slot), not a
    // bespoke caption line — so the two surfaces render one card, not two.
    const name = within(screen.getByTestId('asset-tile-rel-1')).getByTestId('compact-card-label');
    expect(name).toHaveTextContent('STAGE_A_WIDE_001');
    expect(name.className).toContain('text-card-metadata-value');
    expect(name.className).not.toContain('font-mono');
  });

  it('falls back to the untitled label for a blank title, not an empty line', async () => {
    route({ definition: oneSection(gallery()), rows: [rowDoc(1, { title: '' })] });
    renderRoute();
    await awaitRenderer();
    await waitFor(() =>
      expect(
        within(screen.getByTestId('asset-tile-rel-1')).getByTestId('compact-card-label')
      ).toHaveTextContent('VIEW_RENDERER.UNTITLED_ENTITY')
    );
  });

  /**
   * The earlier rejection, REVERSED — and the one guarantee that survives it.
   *
   * The original tile was hand-built partly to avoid `CardConfigProvider` (`useCardConfig`
   * throws without one, so a card-family tile would have degraded into the section error
   * boundary) and partly because `MediaRenderer`'s `video` entry was believed to mount an
   * Omakase player in view. The section now SUPPLIES the provider and renders the shared
   * card, so the first half is settled by construction.
   *
   * The second half still matters and is still asserted: `VideoRenderer` shows a POSTER by
   * default and arms one bounded player only on pointer-enter/focus through
   * `useCardPlayerSlot`. So a video row sitting in an untouched gallery must mount no
   * `<video>` and no `<audio>` — which is the property the original objection was really
   * about, and the one a regression here would actually cost.
   */
  it('renders the shared card and mounts no player for an untouched video row', async () => {
    route({
      definition: oneSection(gallery()),
      rows: [rowDoc(1, { assetType: 'video', thumbnail: '/media/thumb/v.webp' })],
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());
    // The provider is supplied, so the card does not throw into the boundary.
    expect(screen.queryByTestId('section-error')).not.toBeInTheDocument();
    expect(document.querySelector('[data-testid="feature-error-fallback"]')).toBeNull();
    // It really is the shared family now, not a look-alike.
    expect(screen.getByTestId('compact-asset-card')).toBeInTheDocument();
    // No decode pipeline for a row nobody has touched — poster only.
    expect(document.querySelector('video')).toBeNull();
    expect(document.querySelector('audio')).toBeNull();
  });
});

// The skeleton and the render agree

describe('the skeleton agrees with what renders', () => {
  const rows = Array.from({ length: 12 }, (_, index) => rowDoc(index + 1));

  it.each([
    ['asset-gallery', 4, /^asset-tile-rel-/],
    ['asset-table', 6, /^asset-table-row-rel-/],
  ])(
    '%s renders exactly the %i items that fed its skeleton height',
    async (component, previewSize, pattern) => {
      route({
        definition: oneSection({ id: 'assets', component, label: 'Assets' }),
        rows,
        total: 40,
      });
      renderRoute();
      await awaitRenderer();
      await waitFor(() => expect(screen.getAllByTestId(pattern)).toHaveLength(previewSize));
      expect(sectionParams()[0].pageSize).toBe(String(previewSize));
    }
  );

  /**
   * The grid's columns and the placeholder's divisor come from one declaration, so the class
   * on the rendered grid is the same one `sectionGridClass` derives from the spec. jsdom
   * resolves no layout, so this asserts the CLASS rather than a measured height.
   */
  it('paints the gallery grid with the class its own skeleton spec registers', async () => {
    route({ definition: oneSection(gallery()), rows, total: 12 });
    renderRoute();
    await awaitRenderer();

    const grid = await waitFor(() => screen.getByTestId('asset-gallery-assets'));
    expect(grid.className).toContain('grid-cols-2');
    expect(grid.className).toContain('@min-[640px]:grid-cols-4');
  });

  /*
    Proof that the MOUNTED PENDING state and the LAZY PLACEHOLDER reserve the same item
    block.

    They did not. `AssetPending` drew a `Skeleton` at the FULL `sectionSkeletonHeight` while
    the component rendered the real count line and the real chip row ABOVE it, so the chrome
    addend was on screen twice — a default gallery reserved 267px as a placeholder, occupied
    321px while mounted-pending and 254px loaded. Two shifts on one lazy arrival.

    jsdom resolves no heights, so every term is composed BY VALUE from one literal per
    rendered piece; the only number READ from the DOM is the
    skeleton's own inline `height`, which jsdom does store. The two sides differ in exactly
    two named terms and nothing else: the mounted section pays two `space-y-2` gaps the model
    has no term for, and it does not draw the footer the placeholder reserved (nothing is
    known to overflow while the read is unsettled).
  */
  const SPACE_2 = 8;
  const COUNT_LINE = 14;
  const CHIP_ROW = 4 * 2 + 14 + 1 * 2;
  const FOOTER = SPACE_2 + 1 + 6 + 14;
  const THEAD = 6 * 2 + 14 + 1;
  const TILE_ROW = 200;

  /** The px the pending skeleton's inline `height` publishes. */
  function pendingReserved(): number {
    const pending = screen.getByTestId('asset-pending-assets');
    const skeleton = pending.firstElementChild as HTMLElement;
    return Number(skeleton.style.height.replace('px', ''));
  }

  it.each([
    // component, section, the item block, its chrome addend, and the chrome pieces the
    // MOUNTED-PENDING state does not draw (nothing is known to overflow yet, and the table's
    // `<thead>` only exists once there is a table).
    ['asset-gallery', gallery, 2 * TILE_ROW, ASSET_GALLERY_CHROME, FOOTER] as const,
    ['asset-table', table, 6 * ASSET_TABLE_ROW_HEIGHT, ASSET_TABLE_CHROME, FOOTER + THEAD] as const,
  ])(
    'a mounted-pending %s reserves the ITEM BLOCK, so it agrees with its lazy placeholder',
    async (_component, sectionOf, itemBlock, chrome, notYetDrawn) => {
      const held = deferred<unknown>();
      const section = sectionOf();
      route({
        definition: oneSection(section),
        summary: POPULATED,
        sectionHandler: () => held.promise,
      });
      renderRoute();
      await awaitRenderer();
      await waitFor(() => expect(screen.getByTestId('asset-pending-assets')).toBeInTheDocument());

      // 1. The pending body IS the item block — the same number the model publishes.
      expect(pendingReserved()).toBe(itemBlock);
      expect(pendingReserved()).toBe(sectionSkeletonItemsHeight(section));

      // 2. It is NOT the whole placeholder. That is the defect: the count line and the chip
      //    row are painted above it AND reserved inside it.
      expect(pendingReserved()).not.toBe(itemBlock + chrome);
      expect(pendingReserved()).not.toBe(sectionSkeletonHeight(section));

      // 3. The composite, both sides composed from the literals above. The mounted section
      //    pays two `space-y-2` gaps the model has no term for; the placeholder pays the
      //    chrome pieces nothing has drawn yet. Every other term is shared, so the equality
      //    holds only while the pending body is exactly the item block.
      const MOUNTED_PENDING = COUNT_LINE + SPACE_2 + CHIP_ROW + SPACE_2 + pendingReserved();
      const LAZY_PLACEHOLDER = sectionSkeletonHeight(section);
      expect(MOUNTED_PENDING + notYetDrawn - 2 * SPACE_2).toBe(LAZY_PLACEHOLDER);
      // …and the chrome the mounted state DOES draw is the rest of the addend, so no piece is
      // unaccounted for on either side.
      expect(COUNT_LINE + CHIP_ROW + notYetDrawn).toBe(chrome);

      // 4. And the section does not move when the tiles land: the count line and chip row
      //    are the same two elements before and after, and the item block is what fills.
      held.resolve({
        data: {
          items: rows.slice(0, 4),
          pagination: { nextCursor: null, hasMore: false, pageSize: 4 },
        },
        meta: { summary: { total: 4 } },
      });
      await waitFor(() => expect(screen.queryByTestId('asset-pending-assets')).toBeNull());
      expect(screen.getByTestId('asset-count-assets')).toBeInTheDocument();
      expect(screen.getByTestId('asset-filters-assets')).toBeInTheDocument();
    }
  );

  /**
   * The chip row survives the load, which is why the pending branch was NOT hoisted above the
   * chrome the way `RelationshipListSection` hoists its direction-undecided one: a chip change
   * is what produces most pending states after the first, so dropping the row mid-load would
   * take away the control the reader just used.
   */
  it('keeps the count line and the chip row on screen while a chip change is pending', async () => {
    const filtered = deferred<unknown>();
    route({
      definition: oneSection(gallery()),
      summary: POPULATED,
      sectionHandler: (url) => {
        if (paramsOf(url).get('assetType') === null) {
          return Promise.resolve({
            data: {
              items: rows.slice(0, 4),
              pagination: { nextCursor: null, hasMore: false, pageSize: 4 },
            },
            meta: { summary: { total: 4 } },
          });
        }
        return filtered.promise;
      },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(4));

    await userEvent.click(screen.getByTestId('asset-chip-assets-video'));
    await waitFor(() => expect(screen.getByTestId('asset-pending-assets')).toBeInTheDocument());

    expect(screen.getByTestId('asset-filters-assets')).toBeInTheDocument();
    expect(screen.getByTestId('asset-chip-assets-video')).toHaveAttribute('aria-current', 'true');
    expect(screen.getByTestId('asset-count-assets')).toHaveTextContent('4');
    expect(pendingReserved()).toBe(2 * TILE_ROW);
  });
});

// The table's columns, and the second component's own assertions

describe('the asset table', () => {
  /**
   * The five headers, IN ORDER — the way 1.13's relationship table asserts its own.
   *
   * `At` sits between Role and Linked and is present unconditionally, including for rows
   * with no offset: a column that came and went with the page's contents would shift the
   * header row as the reader pages through appearances.
   */
  it('renders exactly Name / Type / Role / At / Linked as column headers, in that order', async () => {
    route({ definition: oneSection(table({ hideEmptyFields: false })), rows: [rowDoc(1)] });
    renderRoute();
    await awaitRenderer();

    const headers = await waitFor(() => {
      const found = screen.getAllByRole('columnheader');
      expect(found).toHaveLength(5);
      return found;
    });
    expect(headers.map((header) => header.textContent)).toEqual([
      'VIEW_RENDERER.ASSET_COLUMN_NAME',
      'VIEW_RENDERER.ASSET_COLUMN_TYPE',
      'VIEW_RENDERER.ASSET_COLUMN_ROLE',
      'VIEW_RENDERER.ASSET_COLUMN_AT',
      'VIEW_RENDERER.ASSET_COLUMN_LINKED',
    ]);
    // `scope="col"` is what makes them headers for the column rather than for the row.
    for (const header of headers) expect(header).toHaveAttribute('scope', 'col');
  });

  it('renders the edge offset in the At cell, and an em-dash without one', async () => {
    route({
      definition: oneSection(table()),
      rows: [rowDoc(1, { metadata: { startTime: '00:05:34.182' } }), rowDoc(2, { metadata: {} })],
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('asset-row-at-rel-1')).toBeInTheDocument());
    // Truncating, not rounding: this names an in point, and rounding up names a moment the
    // viewer has to scrub backwards to find.
    expect(screen.getByTestId('asset-row-at-rel-1')).toHaveTextContent('5:34');
    expect(screen.getByTestId('asset-row-at-rel-2')).toHaveTextContent('\u2014');
  });

  it('renders the humanized relationshipType in the Role cell, and an em-dash without one', async () => {
    route({
      definition: oneSection(table()),
      rows: [
        rowDoc(1, { relationshipType: 'hasFloorplan' }),
        { ...rowDoc(2), relationshipType: '' },
      ],
    });
    renderRoute();
    await awaitRenderer();

    const role = await waitFor(() => screen.getByTestId('asset-row-role-rel-1'));
    expect(role).toHaveTextContent('Has floorplan');
    expect(role).not.toHaveTextContent('hasFloorplan');
    expect(screen.getByTestId('asset-row-role-rel-2')).toHaveTextContent('\u2014');
  });

  it('formats the Linked cell through formatDate, and em-dashes a missing date', async () => {
    route({
      definition: oneSection(table()),
      rows: [rowDoc(1, { createdAt: '2026-03-04T10:00:00Z' }), rowDoc(2, { createdAt: null })],
    });
    renderRoute();
    await awaitRenderer();

    const linked = await waitFor(() => screen.getByTestId('asset-row-linked-rel-1'));
    // Formatted, not the raw ISO string — the cell is scannable or it is noise.
    expect(linked.textContent).not.toContain('2026-03-04T10:00:00Z');
    expect(linked.textContent).toContain('2026');
    expect(screen.getByTestId('asset-row-linked-rel-2')).toHaveTextContent('\u2014');
  });

  it('labels an empty asset_type Unknown rather than leaving the Type cell blank', async () => {
    route({
      definition: oneSection(table()),
      rows: [rowDoc(1, { assetType: 'video' }), rowDoc(2, { assetType: '' })],
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('asset-row-type-rel-1')).toHaveTextContent('Video')
    );
    expect(screen.getByTestId('asset-row-type-rel-2')).toHaveTextContent(
      'VIEW_RENDERER.ASSET_TYPE_UNKNOWN'
    );
    // The glyph renders in both cells — "no thumbnail" and "unknown type" share one element.
    expect(screen.getByTestId('asset-row-type-rel-2').querySelector('svg')).not.toBeNull();
  });
});

// A filter change resets the expand

describe('a filter change resets the expand', () => {
  const rows = Array.from({ length: 30 }, (_, index) => rowDoc(index + 1));

  /**
   * `expanded` was only ever set true, so after one "View all ›" every later chip click read
   * at `assetPageSize` — 25 by default, up to 100 — unasked, into an `AssetPending` sized for
   * the collapsed preview. The AC's "gallery previews default to 4" held for the first filter
   * only.
   *
   * Asserted on the OUTGOING `pageSize` of the post-change request, which is the thing that
   * changed, and on the rendered count, which is what the reader sees.
   */
  it.each([
    ['a type chip', 'asset-chip-assets-video'] as const,
    ['a saved filter', 'asset-saved-filter-assets-0'] as const,
  ])(
    '%s issues the PREVIEW size again after an expand, not the page size',
    async (_label, testId) => {
      route({
        definition: oneSection(
          gallery({
            bindings: { pageSize: 25 },
            savedFilters: [{ label: 'Photos', predicate: { field: 'tags', value: 'photo' } }],
          })
        ),
        summary: POPULATED,
        rows,
        total: 40,
        byAssetType: { video: { rows, total: 40 } },
        byPredicates: { '{"tags":"photo"}': { rows, total: 40 } },
      });
      renderRoute();
      await awaitRenderer();
      await waitFor(() => expect(screen.getByTestId('asset-view-all-assets')).toBeInTheDocument());

      await userEvent.click(screen.getByTestId('asset-view-all-assets'));
      await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(25));
      expect(sectionParams()[1].pageSize).toBe('25');

      await userEvent.click(screen.getByTestId(testId));

      await waitFor(() => expect(sectionParams()).toHaveLength(3));
      // Back to the preview size the definition asked for — and the section says so.
      expect(sectionParams()[2].pageSize).toBe('4');
      await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(4));
      // …and "View all ›" is offered again, because the section is collapsed again.
      expect(screen.getByTestId('asset-view-all-assets')).toBeInTheDocument();
    }
  );

  it('the clear-filter affordance collapses the section too', async () => {
    route({
      definition: oneSection(gallery({ bindings: { pageSize: 25 } })),
      summary: POPULATED,
      rows,
      total: 40,
      byAssetType: { video: { rows: [], total: 0 } },
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-view-all-assets')).toBeInTheDocument());
    await userEvent.click(screen.getByTestId('asset-view-all-assets'));
    await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(25));

    await userEvent.click(screen.getByTestId('asset-chip-assets-video'));
    await waitFor(() =>
      expect(screen.getByTestId('asset-clear-filter-assets')).toBeInTheDocument()
    );
    await userEvent.click(screen.getByTestId('asset-clear-filter-assets'));

    await waitFor(() => expect(screen.getAllByTestId(/^asset-tile-rel-/)).toHaveLength(4));
    const issued = sectionParams();
    expect(issued[issued.length - 1].pageSize).toBe('4');
  });
});

// The page-open read set is unchanged

describe('page-open reads', () => {
  /**
   * `needsRelationshipCatalog` deliberately excludes both asset components, so an asset
   * page must not acquire a fourth page-open read. Asserted as an exact absence over the
   * whole request list.
   */
  it('an asset section adds no relationship-types read', async () => {
    route({ definition: oneSection(gallery()), rows: [rowDoc(1)] });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());
    await settleEverythingElse();

    expect(
      mockGet.mock.calls
        .map(([url]) => url as string)
        .filter((url) => url.includes('relationship-types'))
    ).toEqual([]);
  });
});

/**
 * The related-assets tiles behave like every other card on the page.
 *
 * A tile that armed a player on visibility replaced its own thumbnail with a black box while
 * the engine loaded, so one tile on a detail page was mid-load while the entity cards beside
 * it were stills. Same `armOn` control, same answer.
 */
describe('asset-gallery tiles arm on hover, not on arrival', () => {
  it('mounts NO player on arrival — the tile stays a still', async () => {
    route({ definition: oneSection(gallery()), rows: [rowDoc(1)], total: 1 });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByTestId('asset-tile-rel-1')).toBeInTheDocument());
    await settleEverythingElse();

    expect(document.querySelectorAll('video')).toHaveLength(0);
  });

  it('sizes from the shared ladder, so tiles cannot balloon past the cards', () => {
    expect(SKELETON_GRIDS.assetGallery.maxColumns).toBe(8);
    expect(SKELETON_GRIDS.assetGallery.className).toContain('@min-[2200px]:grid-cols-8');
  });
});

describe('hiding empty columns and empty sections', () => {
  const headerNames = async () =>
    (await waitFor(() => screen.getAllByRole('columnheader'))).map((header) => header.textContent);

  it('drops the At column when no loaded row has an offset', async () => {
    route({ definition: oneSection(table()), rows: [rowDoc(1), rowDoc(2)] });
    renderRoute();
    await awaitRenderer();

    expect(await headerNames()).toEqual([
      'VIEW_RENDERER.ASSET_COLUMN_NAME',
      'VIEW_RENDERER.ASSET_COLUMN_TYPE',
      'VIEW_RENDERER.ASSET_COLUMN_ROLE',
      'VIEW_RENDERER.ASSET_COLUMN_LINKED',
    ]);
    expect(screen.queryByTestId('asset-row-at-rel-1')).not.toBeInTheDocument();
  });

  it('keeps the At column when one row has an offset', async () => {
    route({
      definition: oneSection(table()),
      rows: [rowDoc(1), rowDoc(2, { metadata: { startTime: '00:05:34.182' } })],
    });
    renderRoute();
    await awaitRenderer();

    expect(await headerNames()).toContain('VIEW_RENDERER.ASSET_COLUMN_AT');
    expect(screen.getByTestId('asset-row-at-rel-1')).toHaveTextContent('\u2014');
  });

  it('drops Role and Linked when no row has either', async () => {
    route({
      definition: oneSection(table()),
      rows: [rowDoc(1, { relationshipType: '', createdAt: null })],
    });
    renderRoute();
    await awaitRenderer();

    expect(await headerNames()).toEqual([
      'VIEW_RENDERER.ASSET_COLUMN_NAME',
      'VIEW_RENDERER.ASSET_COLUMN_TYPE',
    ]);
  });

  it('takes an asset section with no assets off the page when hideWhenEmpty is on', async () => {
    route({ definition: oneSection(table({ hideWhenEmpty: true })), rows: [] });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('view-section-assets')).toHaveAttribute('hidden')
    );
  });
});
