/**
 * The four support sections, RENDERED.
 *
 * Integration rather than unit: `supportSectionModel.test.ts` already pins the algebra,
 * so what is worth asserting here is the DOM and the NETWORK — that a marker is not an
 * anchor, that the malformed omission keeps its neighbours, that the geo OBJECT arm
 * reaches the screen at all (it is the arm `coerceBindingValue` would have nulled), that
 * the three map states are distinguishable, that the launcher never draws a button it
 * cannot honour, and that the help body is escaped.
 *
 * Real QueryClient, real hooks, real registry. Only the HTTP layer, the logger, i18n and
 * the router's `Link` are stubbed.
 *
 * Three harness properties the rows below depend on, stated once:
 *
 * - **the i18n mock returns the KEY**, with interpolation values appended after a colon,
 *   so a row can assert which copy rendered without depending on wording;
 * - **every request URL is recorded in order**, because several claims here are
 *   "issues NO request" / "does not read capabilities", and `.some(...)` over a request
 *   list can prove neither (four stories running, that shape is how a false green ships);
 * - **`installDriveableObserver()`** replaces the setup file's no-op
 *   `IntersectionObserver`, so a section past `EAGER_SECTION_COUNT` stays a skeleton
 *   until a test drives it — which is exactly the pre-mount-anchor case (a header link to a
 *   section that has not mounted yet).
 *
 * **Every fixture is ENVELOPED** (`{data, meta}`), because `json_response` always wraps.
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

// The NO-PROVIDER map path, explicitly. `getMapStyleUrl()` now defaults ON (the
// same-origin proxy is probed rather than pre-declared), so the placeholder +
// centred-pin states this suite pins would otherwise mount the real MapLibre
// tile — which jsdom cannot host. `mapSectionRealMap.test.tsx` owns that branch.
vi.mock('@/config/awsConfig', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/config/awsConfig')>();
  return { ...actual, getMapStyleUrl: () => null };
});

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
import { AssetEmpty } from '../assets/AssetChrome';
import { COMPONENT_REGISTRY } from '../registry';
import { SectionStub } from '../SectionPlaceholders';
import { sectionAnchorId } from '../anchors';
import { DESIGNED_EMPTY_CLASS } from '../emptyBlocks';
import { RelationshipEmpty } from '../relationships/RelationshipChrome';
import { GraphLauncherSection } from '../support/GraphLauncherSection';
import { MapSection } from '../support/MapSection';
import { SupportEmptyBlock } from '../support/SupportChrome';
import { MAP_ZOOM, resetSupportSectionWarnings } from '../support/supportSectionModel';
import { ViewSurfaceProvider, useViewSurface } from '../ViewSurfaceContext';
import {
  ENTITY_ID,
  body,
  entityTypes,
  envelope,
  installDriveableObserver,
  intersect,
  resolved,
  summaryDoc,
} from './viewFixtures';
import { entityKeys, type ContextSummary } from '../../api';
import { capabilitiesKey } from '@/shared/api/capabilities';
import type { Entity } from '../../types';
import type { ViewDefinitionBody, ViewSectionDefinition } from '../types';

// Fixtures

interface RouteOptions {
  definition: ViewDefinitionBody;
  summary?: Partial<ContextSummary>;
  /** `entity.metadata` — every timeline and map binding resolves out of this. */
  metadata?: Record<string, unknown>;
  /** The effective capabilities document, for the map's geo-type classification. */
  capabilities?: Record<string, unknown>;
  /** Hold the entity read, so the "before it lands" rows have a window to assert in. */
  holdEntity?: boolean;
  /** Hold the summary read. */
  holdSummary?: boolean;
  /** Hold the capabilities read, so the "before it answers" rows have a window. */
  holdCapabilities?: boolean;
  /** REJECT the capabilities read — a 403/500 on a grants-bearing endpoint. */
  failCapabilities?: boolean;
  entityTypeId?: string;
}

/** A promise whose settling the test controls. */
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
 * For asserting an ABSENCE at a specific moment: proving something does not arrive needs
 * a point in time after which it would have.
 */
async function settleEverythingElse(turns = 3): Promise<void> {
  for (let turn = 0; turn < turns; turn += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

/**
 * Wire the HTTP layer, and hand back the releases for whatever was held.
 *
 * The releases are what make a "nothing was claimed / reported in this window" row
 * complete: an absence asserted while a read is held only means something if the same
 * row then lets the read answer and asserts what arrives. Rows that hold nothing ignore
 * the return value.
 */
function route(options: RouteOptions) {
  const heldEntity = deferred<unknown>();
  const heldSummary = deferred<unknown>();
  const heldCapabilities = deferred<unknown>();
  const typeId = options.entityTypeId ?? 'location';
  const entityPayload = () =>
    envelope({
      entityId: ENTITY_ID,
      entityTypeId: typeId,
      name: 'Stage A',
      metadata: options.metadata ?? {},
    });

  mockGet.mockImplementation((url: string) => {
    if (url.startsWith('entity-views/resolve')) {
      return Promise.resolve(envelope(resolved(options.definition)));
    }
    if (url.endsWith('/context-summary')) {
      if (options.holdSummary) return heldSummary.promise;
      return Promise.resolve(
        envelope(summaryDoc({ entityType: typeId, ...(options.summary ?? {}) }))
      );
    }
    if (url === 'entities/types') {
      return Promise.resolve(entityTypes([{ id: typeId, displayName: 'Location' }]));
    }
    if (url === 'entities/relationship-types') {
      return Promise.resolve(
        envelope({ items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 0 } })
      );
    }
    if (url.startsWith('schemas/capabilities')) {
      if (options.failCapabilities) return Promise.reject(new Error('capabilities forbidden'));
      if (options.holdCapabilities) return heldCapabilities.promise;
      return Promise.resolve(envelope(options.capabilities ?? {}));
    }
    if (url.startsWith('schemas/')) return Promise.resolve(envelope({}));
    if (url === 'entities' || url.startsWith('entities?')) {
      return Promise.resolve(
        envelope({ items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 0 } })
      );
    }
    if (options.holdEntity) return heldEntity.promise;
    return Promise.resolve(entityPayload());
  });

  return {
    releaseEntity: () => heldEntity.resolve(entityPayload()),
    releaseSummary: () =>
      heldSummary.resolve(envelope(summaryDoc({ entityType: typeId, ...(options.summary ?? {}) }))),
    releaseCapabilities: () => heldCapabilities.resolve(envelope(options.capabilities ?? {})),
  };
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

/** Every URL requested so far, in order. */
const requestedUrls = (): string[] => mockGet.mock.calls.map(([url]) => url as string);

/** A one-section definition, so nothing needs the lazy observer driven. */
function oneSection(
  section: ViewSectionDefinition,
  extra: Partial<ViewDefinitionBody> = {}
): ViewDefinitionBody {
  return body({ entityTypeId: 'location', sections: [section], ...extra });
}

const timeline = (overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition => ({
  id: 'dates',
  component: 'timeline',
  label: 'Dates',
  ...overrides,
});

const mapSection = (overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition => ({
  id: 'map',
  component: 'map',
  label: 'Location',
  ...overrides,
});

const launcher = (overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition => ({
  id: 'graph',
  component: 'graph-launcher',
  label: 'Graph',
  ...overrides,
});

const helpBlock = (overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition => ({
  id: 'help',
  component: 'help-block',
  label: 'About this page',
  ...overrides,
});

/** A capabilities document classifying `fields` as `geoPoint` for one entity type. */
function geoCapabilities(typeId: string, fields: string[]) {
  return {
    resolvableTypes: {
      [typeId]: {
        keys: Object.fromEntries(fields.map((field) => [field, { type: 'geoPoint' }])),
      },
    },
  };
}

/** Install a spy clipboard AFTER `userEvent.setup()`, which stubs its own. */
function stubClipboard(writeText: () => Promise<void>) {
  Object.defineProperty(navigator, 'clipboard', {
    value: { writeText },
    configurable: true,
    writable: true,
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  installDriveableObserver();
  resetSupportSectionWarnings();
});

// The timeline

describe('the timeline', () => {
  it('renders one marker per resolved date binding, in timestamp order', async () => {
    route({
      definition: oneSection(timeline({ bindings: { fields: ['closedOn', 'openedOn'] } })),
      metadata: { closedOn: '2024-09-01', openedOn: '2020-01-15' },
    });
    renderRoute();
    await awaitRenderer();

    const scale = await screen.findByTestId('timeline-scale-dates');
    expect(scale).toHaveAttribute('data-marker-count', '2');
    const markers = within(scale).getAllByRole('listitem');
    expect(markers.map((marker) => marker.getAttribute('data-testid'))).toEqual([
      'timeline-marker-dates-openedOn',
      'timeline-marker-dates-closedOn',
    ]);
    // The POSITION is on the GLYPH, in the rail — never on the text cell (see the
    // clustered-dates row below for why) — and as an inline style, because jsdom stores
    // inline properties and resolves no classes.
    const rail = screen.getByTestId('timeline-track-dates');
    const glyphs = [
      screen.getByTestId('timeline-glyph-dates-openedOn'),
      screen.getByTestId('timeline-glyph-dates-closedOn'),
    ];
    expect(glyphs[0].style.left).toBe('8%');
    expect(glyphs[1].style.left).toBe('92%');
    // The rail's own DOM order is the timestamp order too, so the two rows agree by
    // construction rather than by coincidence.
    expect(
      [...rail.querySelectorAll('[data-marker-position]')].map((glyph) =>
        glyph.getAttribute('data-testid')
      )
    ).toEqual(['timeline-glyph-dates-openedOn', 'timeline-glyph-dates-closedOn']);
  });

  /**
   * The marker row keeps the LIST role its `aria-label` depends on.
   *
   * `list-none` is required — a flowed row of cells must not draw bullets — and Safari
   * with VoiceOver drops the implicit `list` role under `list-style: none`. That role is
   * the whole reason the component chose a `<ul>` ("a set of peers in a stated order"),
   * and without it the `aria-label` announces nothing useful either.
   *
   * The `role` attribute is asserted DIRECTLY, not through `getByRole('list')`: jsdom
   * computes the implicit role from the tag and never looks at CSS, so a role query
   * passes with the attribute absent and could not see this.
   */
  it('keeps the marker row announced as a list, which list-none would otherwise strip', async () => {
    route({
      definition: oneSection(timeline({ bindings: { fields: ['openedOn'] } })),
      metadata: { openedOn: '2020-01-15' },
    });
    renderRoute();
    await awaitRenderer();

    const scale = await screen.findByTestId('timeline-scale-dates');
    expect(scale.className).toContain('list-none');
    expect(scale).toHaveAttribute('role', 'list');
    expect(scale).toHaveAttribute('aria-label', 'VIEW_RENDERER.TIMELINE_SCALE_LABEL');
  });

  /**
   * the design system's anatomy, as VALUES: a 5px rail, a 13px ring glyph, and the glyph centred on
   * the rail.
   *
   * Asserted from the rendered inline styles rather than from class names, because jsdom
   * stores inline properties and resolves nothing else — which is exactly how a
   * load-bearing height once survived being TRIPLED: the
   * only thing pinning it was a docstring. The offset is arithmetic on the two
   * dimensions, so this row fails if either changes without the other following.
   */
  it('draws the spine\u2019s 5px rail with a 13px ring glyph centred on it', async () => {
    route({
      definition: oneSection(timeline({ bindings: { fields: ['openedOn', 'closedOn'] } })),
      metadata: { openedOn: '2020-01-15', closedOn: '2024-09-01' },
    });
    renderRoute();
    await awaitRenderer();

    const rail = await screen.findByTestId('timeline-track-dates');
    expect(rail.style.height).toBe('5px');
    const glyph = screen.getByTestId('timeline-glyph-dates-openedOn');
    expect(glyph.style.width).toBe('13px');
    expect(glyph.style.height).toBe('13px');
    // (5 - 13) / 2 — the glyph's centre on the rail's centre, which is what the
    // mockup's `top:-4.5px` against a 5px bar means.
    expect(glyph.style.top).toBe('-4px');
    expect(Number.parseFloat(glyph.style.top) + 13 / 2).toBeCloseTo(5 / 2, 6);
    // The coverage fill spans the COVERED range, not the whole rail.
    const coverage = screen.getByTestId('timeline-coverage-dates');
    expect(coverage.style.left).toBe('8%');
    expect(coverage.style.width).toBe('84%');
  });

  /**
   * **The collision row.** Five real dates with four inside one week resolve to
   * positions 8, 8.34, 8.69, 9.03 and 92 — so text positioned at its own timestamp puts
   * four labels inside a single percentage point while each is 14–29% of the track wide,
   * at every viewport width. Clustered dates are the normal case for a date scale.
   *
   * `DESIGN.md:234` and `mockups/key-entity-page-episode.html` both answer this the same
   * way, and the answer IS the anatomy: position on the glyphs, text in a flowed row of
   * equal cells. So this row asserts that the crowding lands on the rail and that the
   * text row is FLOWED — every cell an equal `flex-1 min-w-0` share with no position of
   * its own. jsdom resolves no layout, so the flow is a class fact and the crowding is an
   * inline-style fact; both are assertable, and a positioned label row fails the first
   * half on the absent inline `left` alone.
   */
  it('crowds the GLYPHS for clustered dates and keeps the label row in equal flowed cells', async () => {
    route({
      definition: oneSection(timeline({ bindings: { fields: ['d1', 'd2', 'd3', 'd4', 'later'] } })),
      // Four inside one week, then one four years out — the span that squeezes them.
      metadata: {
        d1: '2020-01-01',
        d2: '2020-01-03',
        d3: '2020-01-05',
        d4: '2020-01-07',
        later: '2024-01-01',
      },
    });
    renderRoute();
    await awaitRenderer();

    const scale = await screen.findByTestId('timeline-scale-dates');
    const cells = within(scale).getAllByRole('listitem');
    expect(cells).toHaveLength(5);

    // The rail carries the crowding: the four clustered glyphs sit inside ~1.1 points.
    const positions = ['d1', 'd2', 'd3', 'd4', 'later'].map((field) =>
      Number.parseFloat(screen.getByTestId(`timeline-glyph-dates-${field}`).style.left)
    );
    expect(positions[0]).toBeCloseTo(8, 6);
    expect(positions[4]).toBeCloseTo(92, 6);
    expect(positions[3] - positions[0]).toBeLessThan(1.1);

    // The text row does NOT: every cell is an equal share that can shrink and ellipsise,
    // and none of them reads a position.
    for (const cell of cells) {
      expect(cell.className).toContain('flex-1');
      expect(cell.className).toContain('min-w-0');
      expect(cell.className).not.toContain('absolute');
      expect(cell.style.left).toBe('');
      expect(cell.getAttribute('data-marker-position')).toBeNull();
    }
    expect(scale.className).toContain('flex');
    expect(within(cells[1]).getByTestId('timeline-marker-date-dates-d2').className).toContain(
      'truncate'
    );
    // And the two rows are in the same order, so a cell always sits under its glyph.
    expect(cells.map((cell) => cell.getAttribute('data-testid'))).toEqual([
      'timeline-marker-dates-d1',
      'timeline-marker-dates-d2',
      'timeline-marker-dates-d3',
      'timeline-marker-dates-d4',
      'timeline-marker-dates-later',
    ]);
  });

  /**
   * The AC's "malformed values omit per row", with BOTH halves in ONE fixture: the two
   * survivors AND the absentee. A row asserting only the absence would also pass on an
   * implementation that dropped the entire section.
   */
  it('omits a malformed value and keeps its neighbours, saying how many were dropped', async () => {
    route({
      definition: oneSection(timeline({ bindings: { fields: ['openedOn', 'mood', 'closedOn'] } })),
      metadata: { openedOn: '2020-01-15', mood: 'sometime', closedOn: '2024-09-01' },
    });
    renderRoute();
    await awaitRenderer();

    await screen.findByTestId('timeline-marker-dates-openedOn');
    expect(screen.getByTestId('timeline-marker-dates-closedOn')).toBeInTheDocument();
    expect(screen.queryByTestId('timeline-marker-dates-mood')).not.toBeInTheDocument();
    expect(screen.getByTestId('timeline-dropped-dates')).toHaveAttribute('data-dropped-count', '1');
  });

  it('omits an unresolvable binding and a non-date binding with exactly ONE warning', async () => {
    route({
      definition: oneSection(timeline({ bindings: { fields: ['openedOn', 'absent', 'role'] } })),
      metadata: { openedOn: '2020-01-15', role: 'Director' },
    });
    renderRoute();
    await awaitRenderer();

    await screen.findByTestId('timeline-marker-dates-openedOn');
    await settleEverythingElse();
    expect(screen.queryByTestId('timeline-marker-dates-absent')).not.toBeInTheDocument();
    expect(screen.queryByTestId('timeline-marker-dates-role')).not.toBeInTheDocument();
    const timelineWarnings = mockLogger.warn.mock.calls.filter(([message]) =>
      String(message).includes('timeline bindings omitted')
    );
    expect(timelineWarnings).toHaveLength(1);
  });

  /**
   * The load-bearing "informational" row.
   *
   * Asserted by `tagName`, not by an absent `href`: an absent `href` is also what a
   * broken anchor has, so `queryByRole('link')` returning nothing would pass for an
   * `<a>` with no target — which is the very thing this refuses to ship.
   */
  it('renders a marker as a SPAN, never an anchor', async () => {
    route({
      definition: oneSection(timeline({ bindings: { fields: ['openedOn'] } })),
      metadata: { openedOn: '2020-01-15' },
    });
    renderRoute();
    await awaitRenderer();

    const marker = await screen.findByTestId('timeline-marker-dates-openedOn');
    const date = screen.getByTestId('timeline-marker-date-dates-openedOn');
    expect(date.tagName).toBe('SPAN');
    expect(marker.querySelectorAll('a')).toHaveLength(0);
    expect(within(marker).queryByRole('link')).not.toBeInTheDocument();
  });

  /**
   * The timezone row. `formatDate('2024-05-01')` is `Intl.format(new Date(...))`, i.e.
   * midnight UTC rendered locally — the previous day in every negative-offset zone. The
   * marker must show the day the payload STATED.
   *
   * Discriminates on any non-UTC runner (this repo's is `America/Los_Angeles`); a UTC
   * runner cannot tell the two implementations apart, which is recorded on
   * `localCalendarDate`.
   */
  it('renders a date-only marker as the STATED calendar day', async () => {
    route({
      definition: oneSection(timeline({ bindings: { fields: ['openedOn'] } })),
      metadata: { openedOn: '2024-05-01' },
    });
    renderRoute();
    await awaitRenderer();

    const date = await screen.findByTestId('timeline-marker-date-dates-openedOn');
    const stated = new Intl.DateTimeFormat(undefined, {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
    }).format(new Date(2024, 4, 1));
    expect(date).toHaveTextContent(stated);
    // And NOT the UTC instant formatted locally, which is what the shipped `formatDate`
    // path produces for a date-only value.
    const shifted = new Intl.DateTimeFormat(undefined, {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
    }).format(new Date('2024-05-01'));
    if (shifted !== stated) expect(date).not.toHaveTextContent(shifted);
  });

  it('draws the AUTHORING gap for a section with no bound fields', async () => {
    route({ definition: oneSection(timeline()), metadata: {} });
    renderRoute();
    await awaitRenderer();
    expect(await screen.findByTestId('timeline-unbound-dates')).toBeInTheDocument();
    expect(screen.queryByTestId('timeline-empty-dates')).not.toBeInTheDocument();
  });

  it('draws the SETTLED empty scale for bound fields that hold no dates — a different state', async () => {
    route({
      definition: oneSection(timeline({ bindings: { fields: ['openedOn'] } })),
      metadata: { openedOn: 'sometime' },
    });
    renderRoute();
    await awaitRenderer();
    expect(await screen.findByTestId('timeline-empty-dates')).toBeInTheDocument();
    expect(screen.queryByTestId('timeline-unbound-dates')).not.toBeInTheDocument();
  });

  /**
   * The page-open row. Every binding resolves to `null` before the entity read answers, so an
   * implementation that keyed the empty state on `markers.length === 0` alone would draw
   * "no dates to plot" about an unanswered read — the assertion-positioned-after-the-
   * defect shape five stories of this epic have shipped.
   */
  it('draws a placeholder — NOT the empty state — while the entity read is unsettled', async () => {
    route({
      definition: oneSection(timeline({ bindings: { fields: ['openedOn'] } })),
      metadata: { openedOn: '2020-01-15' },
      holdEntity: true,
    });
    renderRoute();
    await awaitRenderer();

    expect(await screen.findByTestId('timeline-pending-dates')).toBeInTheDocument();
    await settleEverythingElse();
    expect(screen.queryByTestId('timeline-empty-dates')).not.toBeInTheDocument();
    expect(screen.queryByTestId('timeline-unbound-dates')).not.toBeInTheDocument();
  });

  /**
   * Decision 1's other channel: nothing may be REPORTED about an unlanded entity either.
   *
   * The row above pins what a reader SEES in that window; this pins what a developer is
   * TOLD. `timelineMarkers` both resolves and logs, so calling it above the entity gate
   * made every timeline with bound fields warn "these bindings resolved to nothing a date
   * scale can place" — naming every bound field, on every cold page open — and then
   * render them correctly a tick later. And because the dedupe key is module-level, that
   * false report suppressed the accurate one.
   *
   * **The deferred-entity harness is load-bearing here.** The other warning row goes
   * through the same route with `Promise.resolve(...)` mocks, so the entity settles in the
   * same microtask batch as resolution and the window this defect lives in is never
   * entered — it passes either way. Holding the entity is what opens the window, and
   * releasing it in the same row is what proves the report was DEFERRED rather than lost.
   */
  it('reports NOTHING while the entity is unsettled, then exactly one drop naming the right reason', async () => {
    const timelineWarnings = () =>
      mockLogger.warn.mock.calls.filter(([message]) =>
        String(message).includes('timeline bindings omitted')
      );

    const { releaseEntity } = route({
      definition: oneSection(timeline({ bindings: { fields: ['openedOn', 'closedOn'] } })),
      // Both fields RESOLVE and hold garbage, so the honest reason is `not-a-date` — the
      // one authoring mistake this log exists to diagnose. With the entity unlanded they
      // would both drop as `unresolvable` instead, which is the false report.
      metadata: { openedOn: 'sometime', closedOn: 'whenever' },
      holdEntity: true,
    });
    renderRoute();
    await awaitRenderer();
    await screen.findByTestId('timeline-pending-dates');
    await settleEverythingElse();

    expect(timelineWarnings()).toEqual([]);

    releaseEntity();
    await settleEverythingElse();
    await screen.findByTestId('timeline-empty-dates');

    const reported = timelineWarnings();
    expect(reported).toHaveLength(1);
    expect(reported[0][1]).toMatchObject({
      sectionId: 'dates',
      dropped: [
        { field: 'openedOn', reason: 'not-a-date' },
        { field: 'closedOn', reason: 'not-a-date' },
      ],
    });
  });

  it('issues NO request of its own — the whole request list is the page-open set', async () => {
    route({
      definition: oneSection(timeline({ bindings: { fields: ['openedOn'] } })),
      metadata: { openedOn: '2020-01-15' },
    });
    renderRoute();
    await awaitRenderer();
    await screen.findByTestId('timeline-marker-dates-openedOn');
    await settleEverythingElse();

    // The EXACT list, not `.some(...)`: the claim is that nothing extra was requested.
    expect(requestedUrls().filter((url) => url.includes('/sections/'))).toEqual([]);
    expect(requestedUrls().filter((url) => url.includes('graph'))).toEqual([]);
    expect(requestedUrls().filter((url) => url.startsWith('schemas/capabilities'))).toEqual([]);
  });
});

// The map card

describe('the map card', () => {
  it('renders every piece the card owns with NO provider', async () => {
    route({ definition: oneSection(mapSection()), metadata: {} });
    renderRoute();
    await awaitRenderer();

    await screen.findByTestId('map-card-map');
    // The tile is the honest map-provider placeholder, and it says the PROVIDER is pending
    // rather than that data is missing.
    expect(screen.getByTestId('map-tile-placeholder-map')).toHaveTextContent(
      'VIEW_RENDERER.MAP_PROVIDER_PENDING'
    );
    expect(screen.getByTestId('map-zoom-out-map')).toBeInTheDocument();
    expect(screen.getByTestId('map-zoom-in-map')).toBeInTheDocument();
    expect(screen.getByTestId('map-expand-map')).toBeInTheDocument();
    // The dashed register, so the tile reads as the same class of placeholder the two
    // designed empty states do.
    const tile = screen.getByTestId('map-tile-map');
    expect(tile.className).toContain('border-dashed');
    expect(tile.className).toContain('rounded-xl');
    expect(tile.className).toContain('bg-ev-marker-ground');
  });

  /**
   * The load-bearing geo row: a capabilities-typed `geoPoint` is an OBJECT, and
   * `coerceBindingValue` returns `null` for every object — so the shipped resolver can
   * structurally never surface one. Asserting the RENDERED coordinate is what proves the
   * object-aware resolver reached the screen; asserting the model's return value would
   * pass with the component still unable to draw it.
   */
  it('renders the coordinate from a capabilities-typed geoPoint OBJECT, and names that source', async () => {
    route({
      definition: oneSection(mapSection({ bindings: { fields: ['coordinate'] } })),
      metadata: { coordinate: { lat: 51.5072, lon: -0.1276 } },
      capabilities: geoCapabilities('location', ['coordinate']),
    });
    renderRoute();
    await awaitRenderer();

    const line = await screen.findByTestId('map-coordinates-map');
    expect(line).toHaveTextContent('51.5072, -0.1276');
    expect(line).toHaveAttribute('data-geo-source', 'geoPoint');
    expect(screen.getByTestId('map-tile-map')).toHaveAttribute('data-geo-source', 'geoPoint');
    expect(screen.getByTestId('map-pin-map')).toBeInTheDocument();
    // No provider means no projection, so the pin does not claim a position.
    expect(screen.getByTestId('map-pin-map')).toHaveAttribute('data-pin-placement', 'centred');
  });

  /**
   * The `latitude`/`longitude` string convention was REMOVED: it was field-name guessing, and it let a
   * map bound to nothing plot a coordinate. Address and timezone are still
   * conventional and still render; the coordinate does not, and the card says why
   * with its designed no-coordinate state rather than an accusation (nothing is bound,
   * so nothing was bound wrongly).
   */
  it('does NOT read the removed latitude/longitude STRINGS; address and timezone still render', async () => {
    route({
      definition: oneSection(mapSection()),
      metadata: {
        latitude: '51.5072',
        longitude: '-0.1276',
        address: '5 Elm Street',
        timezone: 'Europe/London',
      },
    });
    renderRoute();
    await awaitRenderer();

    expect(await screen.findByTestId('map-no-data-map')).toBeInTheDocument();
    expect(screen.queryByTestId('map-coordinates-map')).not.toBeInTheDocument();
    expect(screen.queryByTestId('map-unbound-map')).not.toBeInTheDocument();
    expect(screen.getByTestId('map-tile-map')).toHaveAttribute('data-geo-source', 'none');
    expect(screen.getByTestId('map-address-map')).toHaveTextContent('5 Elm Street');
    expect(screen.getByTestId('map-timezone-map')).toHaveTextContent('Europe/London');
  });

  /**
   * The pin and the tile caption were both centred, so on any location that HAS a
   * coordinate — the normal case, and every seeded location — the 28px ring was drawn
   * straight through the caption text ("MAP NOT ⊙VAILABLE", observed on a dev environment).
   *
   * The pin does not move: with no provider there is no projection, so centred plus an
   * "indicative" accessible name is the only honest placement (asserted two rows above).
   * The CAPTION yields, and only when a pin is actually drawn — which is why both
   * directions are pinned here rather than just the offset.
   */
  it('offsets the tile caption clear of the pin, and only when a pin is drawn', async () => {
    route({
      definition: oneSection(mapSection({ bindings: { fields: ['coordinate'] } })),
      metadata: { coordinate: { lat: 51.5072, lon: -0.1276 } },
      capabilities: geoCapabilities('location', ['coordinate']),
    });
    renderRoute();
    await awaitRenderer();

    await screen.findByTestId('map-pin-map');
    expect(screen.getByTestId('map-tile-placeholder-map').className).toContain('translate-y-11');
  });

  it('leaves the tile caption centred when there is no pin to collide with', async () => {
    route({ definition: oneSection(mapSection()), metadata: { address: '5 Elm Street' } });
    renderRoute();
    await awaitRenderer();

    await screen.findByTestId('map-no-data-map');
    expect(screen.queryByTestId('map-pin-map')).not.toBeInTheDocument();
    expect(screen.getByTestId('map-tile-placeholder-map').className).not.toContain(
      'translate-y-11'
    );
  });

  it('draws the designed no-coordinate state, DISTINCT from the tile placeholder', async () => {
    route({ definition: oneSection(mapSection()), metadata: { address: '5 Elm Street' } });
    renderRoute();
    await awaitRenderer();

    // Three separate elements: the provider placeholder is still on the tile, the
    // address line is still real, and the missing coordinate has its own state.
    const noData = await screen.findByTestId('map-no-data-map');
    expect(screen.getByTestId('map-tile-placeholder-map')).toBeInTheDocument();
    expect(noData).not.toBe(screen.getByTestId('map-tile-placeholder-map'));
    expect(screen.getByTestId('map-address-map')).toBeInTheDocument();
    expect(screen.queryByTestId('map-pin-map')).not.toBeInTheDocument();
    expect(screen.queryByTestId('map-unbound-map')).not.toBeInTheDocument();
  });

  it('draws the AUTHORING gap when bound fields exist and none is geo-classified', async () => {
    route({
      definition: oneSection(mapSection({ bindings: { fields: ['locationType'] } })),
      // A capability document that answers, and answers "not geo".
      capabilities: { resolvableTypes: { location: { keys: { locationType: { type: 'enum' } } } } },
      metadata: { locationType: 'Stage' },
    });
    renderRoute();
    await awaitRenderer();

    expect(await screen.findByTestId('map-unbound-map')).toBeInTheDocument();
    expect(screen.queryByTestId('map-no-data-map')).not.toBeInTheDocument();
  });

  /**
   * The gap WAITS. Decision 6's sentence is "only claimable once the capability document
   * has ANSWERED", so the in-flight window may not draw it.
   *
   * The row above runs against a fully settled document, which puts its assertion after
   * the window this one is about — the shape five stories of this epic have shipped. So
   * this holds the read open, asserts the accusation is absent while nothing has answered,
   * and then RELEASES it and asserts the accusation arrives: a guard that never lifted
   * would pass the first half and fail the second.
   */
  it('does not accuse the author while the capabilities read is still in flight', async () => {
    const { releaseCapabilities } = route({
      definition: oneSection(mapSection({ bindings: { fields: ['locationType'] } })),
      capabilities: { resolvableTypes: { location: { keys: { locationType: { type: 'enum' } } } } },
      metadata: { locationType: 'Stage' },
      holdCapabilities: true,
    });
    renderRoute();
    await awaitRenderer();
    await screen.findByTestId('map-card-map');
    await settleEverythingElse();

    expect(screen.queryByTestId('map-unbound-map')).not.toBeInTheDocument();
    // The honest floor in the meantime: no coordinate resolved, which is simply true.
    expect(screen.getByTestId('map-no-data-map')).toBeInTheDocument();

    releaseCapabilities();
    expect(await screen.findByTestId('map-unbound-map')).toBeInTheDocument();
  });

  /**
   * **An errored read is not an answered one.** `capabilities` is a shared, 5-minute-cached
   * query behind a grants-bearing endpoint, so a 403 or a 500 is ordinary — and React
   * Query reports `isLoading: false` with `data: undefined` for it, which is the same
   * input shape as "answered, and nothing is geo". Gating on `isLoading` therefore drew
   * the AUTHORING accusation for a read that never happened.
   *
   * What must render instead is the state that is still TRUE: no coordinate resolved.
   */
  it('draws the no-data state, never the accusation, when the capabilities read FAILS', async () => {
    route({
      definition: oneSection(mapSection({ bindings: { fields: ['locationType'] } })),
      metadata: { locationType: 'Stage' },
      failCapabilities: true,
    });
    renderRoute();
    await awaitRenderer();
    await screen.findByTestId('map-card-map');
    await settleEverythingElse();

    expect(screen.getByTestId('map-no-data-map')).toBeInTheDocument();
    expect(screen.queryByTestId('map-unbound-map')).not.toBeInTheDocument();
    // The rest of the card is unaffected: a failed classification read is not a section
    // failure, and the tile placeholder is not gated on it.
    expect(screen.getByTestId('map-tile-placeholder-map')).toBeInTheDocument();
  });

  /**
   * A document that ANSWERS but carries no entry for the entity type has said "I do not
   * classify this type", which is not "your bound fields are not geo". `resolvableTypes`
   * enumerates every active type by name, so the missing entry is the document's own
   * statement — and every `isGeoField` lookup misses either way, which is what made this
   * indistinguishable from the authoring mistake.
   *
   * Folded into the no-data state rather than given a third message: `MAP_NO_DATA` states
   * a settled fact about the ENTITY, which is exactly what is true here.
   */
  it('draws the no-data state when the answered document does not classify the entity type', async () => {
    route({
      definition: oneSection(mapSection({ bindings: { fields: ['locationType'] } })),
      metadata: { locationType: 'Stage' },
      // Answers, and classifies a DIFFERENT type — so the token misses.
      capabilities: { resolvableTypes: { person: { keys: { birthDate: { type: 'date' } } } } },
    });
    renderRoute();
    await awaitRenderer();
    await screen.findByTestId('map-card-map');
    await settleEverythingElse();

    expect(screen.getByTestId('map-no-data-map')).toBeInTheDocument();
    expect(screen.queryByTestId('map-unbound-map')).not.toBeInTheDocument();
  });

  it('draws a placeholder for the lines while the entity read is unsettled, and no state claim', async () => {
    route({ definition: oneSection(mapSection()), holdEntity: true });
    renderRoute();
    await awaitRenderer();

    expect(await screen.findByTestId('map-lines-pending-map')).toBeInTheDocument();
    await settleEverythingElse();
    expect(screen.queryByTestId('map-no-data-map')).not.toBeInTheDocument();
    expect(screen.queryByTestId('map-unbound-map')).not.toBeInTheDocument();
    // The card itself renders throughout — the tile is not gated on the entity.
    expect(screen.getByTestId('map-tile-placeholder-map')).toBeInTheDocument();
  });

  it('writes the DISPLAYED coordinate string to the clipboard, and survives a rejection', async () => {
    route({
      definition: oneSection(mapSection({ bindings: { fields: ['coordinate'] } })),
      metadata: { coordinate: { lat: 51.5072, lon: -0.1276 } },
      capabilities: geoCapabilities('location', ['coordinate']),
    });
    renderRoute();
    await awaitRenderer();
    const line = await screen.findByTestId('map-coordinates-map');

    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    await user.click(screen.getByTestId('map-copy-gps-map'));
    // The SAME string the line renders — one formatter, so they cannot differ.
    expect(writeText).toHaveBeenCalledWith(line.textContent);
    expect(writeText).toHaveBeenCalledWith('51.5072, -0.1276');
    await waitFor(() =>
      expect(screen.getByTestId('map-copy-gps-map')).toHaveAttribute('data-copied', 'true')
    );

    const rejecting = vi.fn().mockRejectedValue(new Error('denied'));
    stubClipboard(rejecting);
    await user.click(screen.getByTestId('map-copy-gps-map'));
    await waitFor(() =>
      expect(
        mockLogger.warn.mock.calls.filter(([message]) =>
          String(message).includes('coordinates could not be copied')
        )
      ).toHaveLength(1)
    );
    // The card is still on screen: a clipboard rejection is not a section failure.
    expect(screen.getByTestId('map-coordinates-map')).toBeInTheDocument();
  });

  it('toggles an observable expanded state IN PLACE, and back', async () => {
    route({ definition: oneSection(mapSection()) });
    renderRoute();
    await awaitRenderer();

    const tile = await screen.findByTestId('map-tile-map');
    expect(tile).toHaveAttribute('data-map-expanded', 'false');
    // No `style.size` → the STANDARD preset, defaulted in code.
    expect(tile).toHaveAttribute('data-map-size', 'standard');
    expect(tile.className).toContain('h-[320px]');

    await userEvent.click(screen.getByTestId('map-expand-map'));
    await waitFor(() => expect(tile).toHaveAttribute('data-map-expanded', 'true'));
    // A LITERAL class swap — Tailwind has no safelist here.
    expect(tile.className).toContain('h-[520px]');
    expect(tile.className).not.toContain('h-[320px]');
    // Differentiated by ring and shadow, never by background: `--surface-elevated-bg`
    // equals `--surface-bg` in 56/56 combos, so an "elevated" fill would be identical.
    expect(tile.className).toContain('ring-1');
    expect(tile.className).toContain('shadow-lg');
    // Still in place — no dialog anywhere.
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    await userEvent.click(screen.getByTestId('map-expand-map'));
    await waitFor(() => expect(tile).toHaveAttribute('data-map-expanded', 'false'));
    expect(tile.className).toContain('h-[320px]');
  });

  it('makes the zoom controls change something observable, and stops them at their bound', async () => {
    route({ definition: oneSection(mapSection()) });
    renderRoute();
    await awaitRenderer();

    const tile = await screen.findByTestId('map-tile-map');
    expect(tile).toHaveAttribute('data-map-zoom', String(MAP_ZOOM.default));
    expect(screen.getByTestId('map-zoom-level-map')).toHaveTextContent(String(MAP_ZOOM.default));

    await userEvent.click(screen.getByTestId('map-zoom-in-map'));
    await waitFor(() =>
      expect(tile).toHaveAttribute('data-map-zoom', String(MAP_ZOOM.default + 1))
    );
    expect(screen.getByTestId('map-zoom-level-map')).toHaveTextContent(
      String(MAP_ZOOM.default + 1)
    );

    await userEvent.click(screen.getByTestId('map-zoom-out-map'));
    await waitFor(() => expect(tile).toHaveAttribute('data-map-zoom', String(MAP_ZOOM.default)));

    // Down to the floor: the control disables rather than becoming a press that does
    // nothing. Neither control is ever a dead affordance.
    //
    // The bounds are asserted as LITERALS, not as `MAP_ZOOM.min` against itself: this
    // row read the constant on both sides, so the constant and its own docstring could
    // (and did) disagree about the floor with nothing able to see it.
    for (let step = MAP_ZOOM.default; step > 1; step -= 1) {
      await userEvent.click(screen.getByTestId('map-zoom-out-map'));
    }
    await waitFor(() => expect(tile).toHaveAttribute('data-map-zoom', '1'));
    expect(screen.getByTestId('map-zoom-level-map')).toHaveTextContent('1');
    expect(screen.getByTestId('map-zoom-out-map')).toBeDisabled();
    expect(screen.getByTestId('map-zoom-in-map')).not.toBeDisabled();

    // And up to the ceiling, the other stated end of the range.
    for (let step = 1; step < 22; step += 1) {
      await userEvent.click(screen.getByTestId('map-zoom-in-map'));
    }
    await waitFor(() => expect(tile).toHaveAttribute('data-map-zoom', '22'));
    expect(screen.getByTestId('map-zoom-in-map')).toBeDisabled();
    expect(screen.getByTestId('map-zoom-out-map')).not.toBeDisabled();
  });

  /**
   * The Copy-GPS reset timer is CANCELLED on unmount.
   *
   * `setTimeout(() => setCopied(false), 2000)` with no `clearTimeout` leaves a timer
   * that fires into an unmounted tree when a reader copies and navigates inside two
   * seconds. React 19 logs nothing for that, so the only observable is the timer
   * itself — hence fake timers and a DELTA against the count before the click, which
   * ignores whatever ambient timers the tree already holds.
   *
   * Rendered directly rather than through the route, with the capabilities document and
   * the type catalog PRE-SEEDED in the QueryClient: a coordinate now needs a bound,
   * geo-classified field (the legacy string arm is gone), and seeding the cache is how
   * that resolves synchronously with no async wave to interleave with fake timers.
   */
  it('cancels the Copy-GPS reset timer on unmount, so nothing fires into an unmounted tree', async () => {
    const setSpy = vi.spyOn(globalThis, 'setTimeout');
    const clearSpy = vi.spyOn(globalThis, 'clearTimeout');
    try {
      stubClipboard(vi.fn().mockResolvedValue(undefined));
      const client = new QueryClient({
        defaultOptions: { queries: { retry: false, gcTime: Infinity } },
      });
      client.setQueryData(capabilitiesKey(true), geoCapabilities('location', ['coordinate']));
      client.setQueryData(entityKeys.custom('types'), []);
      const { unmount } = render(
        <QueryClientProvider client={client}>
          <MapSection
            section={mapSection({ bindings: { fields: ['coordinate'] } })}
            entityId={ENTITY_ID}
            entity={
              {
                entityId: ENTITY_ID,
                entityTypeId: 'location',
                name: 'Stage A',
                status: 'active',
                metadata: { coordinate: { lat: 51.5072, lon: -0.1276 } },
              } as unknown as Entity
            }
          />
        </QueryClientProvider>
      );

      setSpy.mockClear();
      await userEvent.click(screen.getByTestId('map-copy-gps-map'));
      await waitFor(() =>
        expect(screen.getByTestId('map-copy-gps-map')).toHaveAttribute('data-copied', 'true')
      );

      // Identified by its 2000ms delay, so no unrelated timer can stand in for it.
      const resetIndex = setSpy.mock.calls.findIndex(([, delay]) => delay === 2000);
      expect(resetIndex).toBeGreaterThanOrEqual(0);
      const handle = setSpy.mock.results[resetIndex]?.value;

      clearSpy.mockClear();
      unmount();
      // Identity, not deep equality: two distinct handles can compare equal by shape.
      expect(clearSpy.mock.calls.some(([cancelled]) => cancelled === handle)).toBe(true);
    } finally {
      setSpy.mockRestore();
      clearSpy.mockRestore();
    }
  });

  /**
   * The map section stays anchor-addressable BEFORE it mounts (the
   * deferred-section guard). The stacked header now hosts the map itself and the
   * stacked content region no longer carries a map section, so this is asserted in the
   * `rail` arrangement — where a map section still renders in the content region and its
   * anchor must resolve to the skeleton before the observer mounts it.
   *
   * The map is section THREE, past `EAGER_SECTION_COUNT`, so it is genuinely a skeleton
   * when the assertion runs.
   */
  it('keeps a rail map section anchor-addressable BEFORE it mounts', async () => {
    route({
      definition: body({
        entityTypeId: 'location',
        arrangement: 'rail',
        sections: [
          helpBlock({ id: 'one', helpText: { body: 'First.' } }),
          helpBlock({ id: 'two', helpText: { body: 'Second.' } }),
          mapSection(),
        ],
      }),
    });
    renderRoute();
    await awaitRenderer();
    await screen.findByTestId('view-section-skeleton-map');

    // Not mounted…
    expect(screen.queryByTestId('map-card-map')).not.toBeInTheDocument();
    // …and still addressable by exactly the id an anchor consumer resolves.
    const anchor = document.getElementById(sectionAnchorId('map'));
    expect(anchor).not.toBeNull();
    expect(anchor).toBe(screen.getByTestId('view-section-skeleton-map'));

    // Driving the observer mounts the card, and the same id moves to its heading.
    intersect(screen.getByTestId('view-section-skeleton-map'));
    await waitFor(() => expect(screen.getByTestId('map-card-map')).toBeInTheDocument());
    expect(document.getElementById(sectionAnchorId('map'))?.tagName).toBe('H2');
  });

  it('reads capabilities ONLY when the section binds fields, so the page-open read set is unchanged', async () => {
    route({ definition: oneSection(mapSection()) });
    renderRoute();
    await awaitRenderer();
    await screen.findByTestId('map-card-map');
    await settleEverythingElse();
    expect(requestedUrls().filter((url) => url.startsWith('schemas/capabilities'))).toEqual([]);
  });

  /**
   * The read is HELD until the entity lands, and then issued exactly once.
   *
   * `EAGER_SECTION_COUNT` is 2, so this map mounts during page open — and an
   * `enabled` gate on the bindings alone made the classification read a FOURTH page-open
   * read for a one-section page. It cannot inform anything that early: the card is
   * drawing its lines placeholder and both consumers of the classification render inside
   * the entity-landed branch. So the read waits, which makes it a section-wave read
   * rather than a page-open one (`EntityViewRoute.parallel.test.tsx` pins the page-open half).
   *
   * Both halves in one row: the exact empty list while the entity is unsettled, and the
   * exact one-element list after it lands. A row asserting only the second would pass on
   * an implementation that never held it.
   */
  it('HOLDS the capabilities read until the entity lands, then issues it exactly once', async () => {
    const capabilityReads = () =>
      requestedUrls().filter((url) => url.startsWith('schemas/capabilities'));

    const { releaseEntity } = route({
      definition: oneSection(mapSection({ bindings: { fields: ['coordinate'] } })),
      metadata: { coordinate: { lat: 1, lon: 2 } },
      capabilities: geoCapabilities('location', ['coordinate']),
      holdEntity: true,
    });
    renderRoute();
    await awaitRenderer();
    await screen.findByTestId('map-lines-pending-map');
    await settleEverythingElse();
    expect(capabilityReads()).toEqual([]);

    releaseEntity();
    await screen.findByTestId('map-coordinates-map');
    await settleEverythingElse();
    expect(capabilityReads()).toEqual(['schemas/capabilities?effective=true']);
  });
});

// The graph launcher

describe('the graph launcher', () => {
  it.each([
    ['both flags on', { enabled: true, launchPoints: { launcherSection: true } }, true],
    ['launcherSection off', { enabled: true, launchPoints: { launcherSection: false } }, false],
    ['enabled off', { enabled: false, launchPoints: { launcherSection: true } }, false],
    ['both undefined', undefined, false],
  ])('%s → placed: %s', async (_name, graph, placed) => {
    route({ definition: oneSection(launcher(), graph ? { graph } : {}) });
    renderRoute();
    await awaitRenderer();

    if (placed) {
      expect(await screen.findByTestId('graph-launcher-graph')).toBeInTheDocument();
      expect(screen.queryByTestId('graph-launcher-unbound-graph')).not.toBeInTheDocument();
    } else {
      expect(await screen.findByTestId('graph-launcher-unbound-graph')).toBeInTheDocument();
      expect(screen.queryByTestId('graph-launcher-graph')).not.toBeInTheDocument();
    }
  });

  /**
   * The Graph Modal is now mounted, so the strip on the real page now DOES carry
   * its button and the pending line is gone. Before that this row asserted the
   * opposite, and correctly: nothing was mounted behind `openGraph`.
   *
   * The dead-affordance guarantee it protected has not been dropped — it is pinned
   * directly below, under a test provider, because the route can no longer produce
   * `available: false`.
   */
  it('renders the strip WITH its button now that a graph surface exists', async () => {
    route({
      definition: oneSection(launcher(), {
        graph: { enabled: true, launchPoints: { launcherSection: true } },
      }),
    });
    renderRoute();
    await awaitRenderer();

    const strip = await screen.findByTestId('graph-launcher-graph');
    expect(strip).toHaveAttribute('data-graph-available', 'true');
    expect(screen.getByTestId('graph-launcher-cta-graph')).toBeInTheDocument();
    expect(screen.queryByTestId('graph-launcher-pending-graph')).not.toBeInTheDocument();
    expect(within(strip).getByText(/GRAPH_LAUNCHER_TITLE/)).toBeInTheDocument();
  });

  it('still renders NO button when no graph surface is available', async () => {
    render(
      <ViewSurfaceProvider
        openVersionHistory={() => {}}
        openAssetPicker={() => {}}
        openLinkRelationship={() => {}}
        launchWorkflow={() => {}}
        openGraph={() => {}}
        graphLaunch={{ launcherSection: true, available: false }}
      >
        <GraphLauncherSection section={launcher()} entityId={ENTITY_ID} />
      </ViewSurfaceProvider>
    );

    const strip = screen.getByTestId('graph-launcher-graph');
    expect(strip).toHaveAttribute('data-graph-available', 'false');
    expect(screen.getByTestId('graph-launcher-pending-graph')).toBeInTheDocument();
    expect(screen.queryByTestId('graph-launcher-cta-graph')).not.toBeInTheDocument();
    // Not hidden either: the author placed a section, so a section renders.
    expect(within(strip).getByText(/GRAPH_LAUNCHER_TITLE/)).toBeInTheDocument();
  });

  it('routes the button through ViewSurfaceContext once a surface exists', async () => {
    const openGraph = vi.fn();
    render(
      <ViewSurfaceProvider
        openVersionHistory={() => {}}
        openAssetPicker={() => {}}
        openLinkRelationship={() => {}}
        launchWorkflow={() => {}}
        openGraph={openGraph}
        graphLaunch={{ launcherSection: true, available: true }}
      >
        <GraphLauncherSection section={launcher()} entityId={ENTITY_ID} />
      </ViewSurfaceProvider>
    );

    const cta = screen.getByTestId('graph-launcher-cta-graph');
    expect(screen.getByTestId('graph-launcher-ready-graph')).toBeInTheDocument();
    expect(screen.queryByTestId('graph-launcher-pending-graph')).not.toBeInTheDocument();
    await userEvent.click(cta);
    expect(openGraph).toHaveBeenCalledTimes(1);
  });

  it('is inert OUTSIDE a provider: nothing is placed and calling the opener does not throw', async () => {
    function Probe() {
      const surface = useViewSurface();
      return (
        <button type="button" data-testid="probe" onClick={() => surface.openGraph()}>
          {String(surface.graphLaunch.launcherSection)}
        </button>
      );
    }
    render(
      <>
        <GraphLauncherSection section={launcher()} entityId={ENTITY_ID} />
        <Probe />
      </>
    );
    // The default reports nothing placed, so the section draws the honest gap.
    expect(screen.getByTestId('graph-launcher-unbound-graph')).toBeInTheDocument();
    expect(screen.getByTestId('probe')).toHaveTextContent('false');
    await userEvent.click(screen.getByTestId('probe'));
    expect(screen.getByTestId('probe')).toBeInTheDocument();
  });
});

// The help block

describe('the help block', () => {
  it('renders the authored title and body', async () => {
    route({
      definition: oneSection(helpBlock({ helpText: { title: 'Read me', body: 'Guidance.' } })),
    });
    renderRoute();
    await awaitRenderer();

    expect(await screen.findByTestId('help-block-title-help')).toHaveTextContent('Read me');
    expect(screen.getByTestId('help-block-body-help')).toHaveTextContent('Guidance.');
    // Not a heading: `ViewSection` already owns the section's `<h2>`.
    expect(screen.getByTestId('help-block-title-help').tagName).toBe('P');
  });

  /**
   * The escaping row. React's text-node escaping is the policy — there is
   * no sanitiser and no parser in this repo — so a script-shaped body must render as
   * VISIBLE TEXT with no `<script>` element anywhere in the document.
   */
  it('renders a script-shaped body as TEXT, with no script element in the document', async () => {
    const hostile = '<script>alert(1)</script>';
    route({ definition: oneSection(helpBlock({ helpText: { body: hostile } })) });
    renderRoute();
    await awaitRenderer();

    const rendered = await screen.findByTestId('help-block-body-help');
    expect(rendered.textContent).toBe(hostile);
    expect(rendered.querySelectorAll('script')).toHaveLength(0);
    expect(document.querySelectorAll('script')).toHaveLength(0);
    // The angle brackets survived as characters rather than becoming markup.
    expect(rendered.innerHTML).toContain('&lt;script&gt;');
  });

  it('preserves an authored multi-line body without a parser', async () => {
    route({
      definition: oneSection(helpBlock({ helpText: { body: 'First line.\nSecond line.' } })),
    });
    renderRoute();
    await awaitRenderer();

    const rendered = await screen.findByTestId('help-block-body-help');
    // The newline is in the text node…
    expect(rendered.textContent).toBe('First line.\nSecond line.');
    // …and `whitespace-pre-line` is what makes it visible. jsdom resolves no layout, so
    // the class is the assertable half of the CSS decision.
    expect(rendered.className).toContain('whitespace-pre-line');
  });

  it('draws the unbound state for NO helpText', async () => {
    route({ definition: oneSection(helpBlock()) });
    renderRoute();
    await awaitRenderer();
    expect(await screen.findByTestId('help-block-unbound-help')).toBeInTheDocument();
    expect(screen.queryByTestId('help-block-body-help')).not.toBeInTheDocument();
  });

  it('draws the unbound state for a BLANK body, which the schema accepts', async () => {
    route({ definition: oneSection(helpBlock({ helpText: { body: '   ' } })) });
    renderRoute();
    await awaitRenderer();
    expect(await screen.findByTestId('help-block-unbound-help')).toBeInTheDocument();
    expect(screen.queryByTestId('help-block-body-help')).not.toBeInTheDocument();
  });
});

// The registry

describe('the registry', () => {
  /**
   * `SectionStub`'s remaining consumers, pinned.
   *
   * It has NO registered value any more, and this row is what stops a future story
   * shipping a placeholder by accident. It is deliberately still exported — a 13th
   * contract key has to be registrable the moment the enum admits one, and the
   * conformance gate compares key sets in both directions — so its survival is asserted
   * too, alongside the fact that an UNKNOWN key is a different state.
   */
  it('registers no SectionStub, and keeps the stub itself available for a future key', () => {
    expect(
      Object.values(COMPONENT_REGISTRY).filter((component) => component === SectionStub)
    ).toEqual([]);
    expect(typeof SectionStub).toBe('function');
    render(<SectionStub section={{ id: 'x', component: 'future-thing' }} entityId={ENTITY_ID} />);
    expect(screen.getByTestId('section-stub')).toHaveTextContent('VIEW_RENDERER.SECTION_NOT_BUILT');
  });

  /** All four render before `summary` lands, and add no page-open read. */
  it('renders all four support sections before the summary answers', async () => {
    route({
      definition: body({
        entityTypeId: 'location',
        // `rail`, not `stacked`: the stacked header now hosts the map itself and drops
        // the content-region map section, so a stacked view would render only three
        // support sections here. This test is about the four SECTIONS rendering (map
        // card included) before summary, which the rail arrangement preserves.
        arrangement: 'rail',
        graph: { enabled: true, launchPoints: { launcherSection: true } },
        sections: [
          timeline({ bindings: { fields: ['openedOn'] } }),
          mapSection(),
          launcher(),
          helpBlock({ helpText: { body: 'Guidance.' } }),
        ],
      }),
      metadata: { openedOn: '2020-01-15' },
      holdSummary: true,
    });
    renderRoute();
    await awaitRenderer();

    // The first two are eager; the other two need the observer driven.
    await screen.findByTestId('timeline-scale-dates');
    expect(screen.getByTestId('map-card-map')).toBeInTheDocument();
    intersect(screen.getByTestId('view-section-skeleton-graph'));
    intersect(screen.getByTestId('view-section-skeleton-help'));
    await waitFor(() => expect(screen.getByTestId('graph-launcher-graph')).toBeInTheDocument());
    expect(screen.getByTestId('help-block-body-help')).toBeInTheDocument();

    await settleEverythingElse();
    // No section read, no graph read, no capabilities read — the exact lists.
    expect(requestedUrls().filter((url) => url.includes('/sections/'))).toEqual([]);
    expect(requestedUrls().filter((url) => url.includes('graph'))).toEqual([]);
    expect(requestedUrls().filter((url) => url.startsWith('schemas/capabilities'))).toEqual([]);
  });

  /**
   * The answer, pinned: the register is ONE VALUE, and every renderer of the
   * state reads it.
   *
   * `RelationshipEmpty` and `AssetEmpty` were deliberately NOT folded into
   * `SupportEmptyBlock` — the CTA half is already correct where it lives, and no 1.15
   * state has a capability-gated CTA — so what is shared is the register, which now
   * lives in `view-renderer/emptyBlocks.ts` and is imported by all three.
   *
   * **This row previously compared TWO of the THREE.** It rendered `AssetEmpty` beside
   * `SupportEmptyBlock`, so `RelationshipEmpty`'s inline copy could be drifted (radius
   * and padding both) with 96/96 still green — which is exactly the drift the
   * arrangement was written to prevent. Every renderer is now compared against the
   * register itself, so re-inlining one and changing it fails here whichever one it is.
   */
  describe('the designed-empty register', () => {
    const REGISTER = [...new Set(DESIGNED_EMPTY_CLASS.split(/\s+/).filter(Boolean))].sort();

    it.each([
      ['the asset empty state', <AssetEmpty key="a" sectionId="probe" />, 'asset-empty-probe'],
      [
        'the relationship empty state',
        <RelationshipEmpty key="r" sectionId="probe" label="Cast" canLink={false} />,
        'relationship-empty-probe',
      ],
      [
        'a support empty block',
        <SupportEmptyBlock key="s" testId="support-probe" title="t" description="d" />,
        'support-probe',
      ],
    ])('is the ONE register in %s', (_name, element, testId) => {
      const { unmount } = render(element);
      const classes = [
        ...new Set(screen.getByTestId(testId).className.split(/\s+/).filter(Boolean)),
      ].sort();
      expect(classes).toEqual(REGISTER);
      unmount();
    });
  });
});
