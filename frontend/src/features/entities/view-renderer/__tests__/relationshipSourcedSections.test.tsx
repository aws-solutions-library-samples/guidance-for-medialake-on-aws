/**
 * The relationship-sourced `map` and `timeline`, and the link bus between them and a
 * `map-linked-cards` list — RENDERED.
 *
 * Integration rather than unit: `mapModel.test.ts`, `relationshipTimelineModel.test.ts`,
 * `linkedRows.test.ts` and `linkBus.test.tsx` pin the algebra and the store, so what is
 * worth asserting here is that the three sections reach the SAME read, draw what the
 * models say, and actually move each other through the provider `ViewComposition` mounts.
 *
 * Real QueryClient, real hooks, real link bus. Stubbed: the HTTP layer, the logger, i18n,
 * the router's `Link`, and MapLibre (jsdom has no WebGL — the stub renders its children,
 * so the markers are real DOM; the pattern is `mapSectionRealMap.test.tsx`'s).
 *
 * The page is a NARRATIVE LOCATION, which has no point of its own: every pin on its map
 * comes from the `depicts` relationship (source `location` → target `narrative-location`,
 * so the section direction is `incoming`).
 */

import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { useState, type ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.fn();

const mockStyleUrl = vi.hoisted(() => ({ current: null as string | null }));

vi.mock('react-map-gl/maplibre', () => ({
  __esModule: true,
  default: (props: Record<string, unknown>) => (
    <div
      data-testid="maplibre-map-stub"
      data-lon={String(props.longitude)}
      data-lat={String(props.latitude)}
      data-zoom={String(props.zoom)}
    >
      {props.children as ReactNode}
    </div>
  ),
  Marker: ({ children }: { children: ReactNode }) => <div>{children}</div>,
}));
vi.mock('maplibre-gl/dist/maplibre-gl.css', () => ({}));
vi.mock('maplibre-gl', () => ({ setWorkerUrl: vi.fn() }));
vi.mock('maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url', () => ({ default: 'worker.js' }));

vi.mock('@/config/awsConfig', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/config/awsConfig')>();
  return { ...actual, getMapStyleUrl: () => mockStyleUrl.current };
});

vi.mock('@/features/auth', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/features/auth')>();
  return { ...actual, useAuthTokens: () => ({ accessToken: 'test-access-token' }) };
});

vi.mock('@/utils/logger', () => ({
  logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));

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
    children: ReactNode;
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

import { LinkBusProvider } from '../linking/LinkBusContext';
import { RelationshipListSection } from '../relationships/RelationshipListSection';
import { resetRelationshipSectionWarnings } from '../relationships/relationshipSectionModel';
import { MapSection } from '../support/MapSection';
import { TimelineSection } from '../support/TimelineSection';
import { entityTypes, envelope } from './viewFixtures';
import type { Entity } from '../../types';
import type { ViewSectionDefinition } from '../types';

// Fixtures

const PAGE_ID = 'nl-1';
const DEPICTS = 'depicts';

const PAGE_ENTITY = {
  id: PAGE_ID,
  entityId: PAGE_ID,
  entityTypeId: 'narrative-location',
  name: "Baker's flat",
  metadata: {},
} as unknown as Entity;

const LONDON = { lat: 51.5072, lon: -0.1276 };
const PARIS = { lat: 48.8566, lon: 2.3522 };

/** One `depicts` row, camelCase like the section route emits it. */
function depictsRow(
  relationshipId: string,
  counterpart: { id: string; title: string; geo: { lat: number; lon: number } | null },
  metadata: Record<string, unknown>,
  createdAt = '2026-01-02T00:00:00Z'
) {
  return {
    relationshipId,
    relationshipType: DEPICTS,
    direction: 'incoming',
    counterpart: {
      entityId: counterpart.id,
      title: counterpart.title,
      subtitle: null,
      thumbnail: null,
      entityTypeId: 'location',
      tombstone: false,
      geo: counterpart.geo,
    },
    metadata,
    createdAt,
    createdBy: 'user-1',
  };
}

const STAGE_A = { id: 'loc-a', title: 'Stage A', geo: LONDON };
const STUDIO_B = { id: 'loc-b', title: 'Studio B', geo: PARIS };
const BACKLOT_C = { id: 'loc-c', title: 'Backlot C', geo: null };

/**
 * Four edges over three places: Stage A is used twice (2009–2012 and 2021), Studio B
 * once (2015–2016), Backlot C — which has no coordinate — once, on one date (2018).
 */
const DATED_ROWS = [
  depictsRow('rel-1', STAGE_A, {
    depictionScope: 'exterior',
    startDate: '2009-01-01',
    endDate: '2012-06-30',
  }),
  depictsRow('rel-2', STUDIO_B, {
    depictionScope: 'interior',
    startDate: '2015-03-01',
    endDate: '2016-01-01',
  }),
  depictsRow('rel-3', BACKLOT_C, { depictionScope: 'exterior', startDate: '2018-01-01' }),
  depictsRow('rel-4', STAGE_A, {
    depictionScope: 'exterior',
    startDate: '2021-01-01',
    endDate: '2021-12-31',
  }),
];

/** `GET entities/relationship-types` — `depicts` goes location → narrative-location. */
const RELATIONSHIP_TYPES = envelope({
  items: [
    {
      id: DEPICTS,
      displayName: 'Depicts',
      reverseLabel: 'Depicted at',
      sourceTypes: ['location'],
      targetTypes: ['narrative-location'],
      cardinality: 'many_to_many',
      allowCircular: false,
      origin: 'system',
    },
  ],
  pagination: { nextCursor: null, hasMore: false, pageSize: 1 },
});

const ENTITY_TYPES = entityTypes([
  { id: 'narrative-location', displayName: 'Narrative location' },
  { id: 'location', displayName: 'Location' },
]);

/** The style document the stubbed `fetch` serves for the real-map path. */
const STYLE = {
  version: 8,
  sources: { esri: { type: 'vector', tiles: ['/v1/entities/maps/tiles/{z}/{x}/{y}'] } },
  sprite: '/v1/entities/maps/sprites/sprites',
  glyphs: '/v1/entities/maps/glyphs/{fontstack}/{range}',
  layers: [],
};

interface Answer {
  /** The full row list. The fixture slices it by the REQUESTED pageSize. */
  rows: Array<ReturnType<typeof depictsRow>>;
  /** `meta.summary.total`; defaults to the row count. */
  total?: number;
}

function paramsOf(url: string): URLSearchParams {
  return new URLSearchParams(url.slice(url.indexOf('?') + 1));
}

/** Wire the HTTP layer. Every section read is answered from `answer`, page-sliced. */
function serve(answer: Answer) {
  mockGet.mockImplementation((url: string) => {
    if (url === 'entities/types') return Promise.resolve(ENTITY_TYPES);
    if (url === 'entities/relationship-types') return Promise.resolve(RELATIONSHIP_TYPES);
    if (url.includes('/sections/relationships')) {
      const pageSize = Number(paramsOf(url).get('pageSize') ?? '25');
      const page = answer.rows.slice(0, pageSize);
      return Promise.resolve({
        data: {
          items: page,
          pagination: { nextCursor: null, hasMore: page.length < answer.rows.length, pageSize },
        },
        meta: { summary: { total: answer.total ?? answer.rows.length } },
      });
    }
    return Promise.resolve(
      envelope({ items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 0 } })
    );
  });
}

const urls = (): string[] => mockGet.mock.calls.map(([url]) => url as string);
const sectionUrls = () => urls().filter((url) => url.includes('/sections/relationships'));

/** Flush every read that can settle — for asserting an ABSENCE. */
async function settle(turns = 3): Promise<void> {
  for (let turn = 0; turn < turns; turn += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

const COMPONENTS = {
  map: MapSection,
  timeline: TimelineSection,
  'relationship-list': RelationshipListSection,
} as const;

/** The sections, side by side under ONE link bus — what `ViewComposition` mounts. */
function renderPage(sections: ViewSectionDefinition[]) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  return render(
    <QueryClientProvider client={client}>
      <LinkBusProvider scope={PAGE_ID}>
        {sections.map((section) => {
          const Component = COMPONENTS[section.component as keyof typeof COMPONENTS];
          return (
            <Component key={section.id} section={section} entityId={PAGE_ID} entity={PAGE_ENTITY} />
          );
        })}
      </LinkBusProvider>
    </QueryClientProvider>
  );
}

function placesMap(overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition {
  return {
    id: 'places',
    component: 'map',
    label: 'Places',
    relationshipProfile: { relationshipType: DEPICTS, edgeFields: ['depictionScope'] },
    ...overrides,
  } as ViewSectionDefinition;
}

function whenTimeline(overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition {
  return {
    id: 'when',
    component: 'timeline',
    label: 'When',
    relationshipProfile: { relationshipType: DEPICTS, edgeFields: ['depictionScope'] },
    ...overrides,
  } as ViewSectionDefinition;
}

function linkedCards(overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition {
  return {
    id: 'cards',
    component: 'relationship-list',
    label: 'Locations',
    relationshipProfile: { relationshipType: DEPICTS, renderer: 'map-linked-cards' },
    ...overrides,
  } as ViewSectionDefinition;
}

beforeEach(() => {
  vi.clearAllMocks();
  resetRelationshipSectionWarnings();
  mockStyleUrl.current = null;
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => STYLE }));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

// The map's relationship source

describe('a relationship-sourced map', () => {
  it('draws one numbered, category-ringed pin per located counterpart', async () => {
    mockStyleUrl.current = '/v1/entities/maps/style-descriptor';
    serve({ rows: DATED_ROWS });
    renderPage([placesMap()]);

    // Stage A appears on two rows and is ONE pin; Backlot C has no coordinate.
    const first = await screen.findByTestId('map-marker-places-1');
    const second = screen.getByTestId('map-marker-places-2');
    expect(first).toHaveAttribute('data-marker-id', STAGE_A.id);
    expect(first).toHaveAttribute('data-category', 'exterior');
    expect(first).toHaveTextContent('1');
    expect(second).toHaveAttribute('data-marker-id', STUDIO_B.id);
    expect(second).toHaveAttribute('data-category', 'interior');
    expect(screen.queryByTestId('map-marker-places-3')).not.toBeInTheDocument();
    expect(screen.getByTestId('map-tile-places')).toHaveAttribute('data-marker-count', '2');
    // A narrative location has no point of its own, so there is no anchor pin.
    expect(screen.queryByTestId('map-pin-plotted-places')).not.toBeInTheDocument();

    // The ring is the category ramp step the legend shows for the same value.
    expect(first.className).toContain('ring-ev-cat-1');
    expect(second.className).toContain('ring-ev-cat-2');

    // The read is the shared relationship read, in the derived direction, one full page.
    const [read] = sectionUrls();
    expect(paramsOf(read).get('relationshipType')).toBe(DEPICTS);
    expect(paramsOf(read).get('direction')).toBe('incoming');
    expect(paramsOf(read).get('pageSize')).toBe('25');
  });

  it('labels the categories in a legend, in the vocabulary order', async () => {
    serve({ rows: DATED_ROWS });
    renderPage([placesMap()]);

    const legend = await screen.findByTestId('map-legend-places');
    expect(legend).toHaveAttribute('data-legend-field', 'depictionScope');
    const entries = within(legend).getAllByRole('listitem');
    expect(entries.map((entry) => entry.getAttribute('data-testid'))).toEqual([
      'map-legend-entry-places-exterior',
      'map-legend-entry-places-interior',
    ]);
    expect(entries[0]).toHaveTextContent('VIEW_RENDERER.EDGE_VALUE.DEPICTION_SCOPE_EXTERIOR');
    expect(entries[0]).toHaveAttribute('data-category-slot', '1');
    expect(entries[1]).toHaveAttribute('data-category-slot', '2');
    expect(screen.queryByTestId('map-legend-other-places')).not.toBeInTheDocument();
  });

  it('mirrors the pins in a keyboard list, and says which counterparts it could not place', async () => {
    // No basemap: the related pins exist ONLY in the list — never drawn without a projection.
    serve({ rows: DATED_ROWS });
    renderPage([placesMap()]);

    const list = await screen.findByTestId('map-pin-list-places');
    const buttons = within(list).getAllByRole('button');
    expect(buttons).toHaveLength(2);
    expect(screen.getByTestId('map-pin-button-places-1')).toHaveTextContent(
      'VIEW_RENDERER.MAP_PIN_RELATED_CATEGORY:1,Stage A,VIEW_RENDERER.EDGE_VALUE.DEPICTION_SCOPE_EXTERIOR'
    );
    expect(screen.getByTestId('map-tile-placeholder-places')).toBeInTheDocument();
    expect(screen.queryByTestId('map-marker-places-1')).not.toBeInTheDocument();
    expect(screen.getByTestId('map-unlocated-places')).toHaveTextContent(
      'VIEW_RENDERER.MAP_UNLOCATED:1'
    );
    expect(screen.queryByTestId('map-showing-places')).not.toBeInTheDocument();
  });

  it('says "showing N of M" when the relationship is longer than its page', async () => {
    serve({ rows: DATED_ROWS });
    renderPage([
      placesMap({
        relationshipProfile: {
          relationshipType: DEPICTS,
          edgeFields: ['depictionScope'],
          pageSize: 2,
        },
      }),
    ]);

    await waitFor(() =>
      expect(screen.getByTestId('map-showing-places')).toHaveTextContent(
        'VIEW_RENDERER.MAP_SHOWING:2,4'
      )
    );
    expect(paramsOf(sectionUrls()[0]).get('pageSize')).toBe('2');
  });

  it('a relationship with nothing placeable is a fact about the data, not an authoring gap', async () => {
    serve({
      rows: [depictsRow('rel-9', BACKLOT_C, { depictionScope: 'exterior' })],
    });
    renderPage([placesMap()]);

    expect(await screen.findByTestId('map-related-none-places')).toBeInTheDocument();
    expect(screen.queryByTestId('map-unbound-places')).not.toBeInTheDocument();
    expect(screen.queryByTestId('map-no-data-places')).not.toBeInTheDocument();
    expect(screen.queryByTestId('map-pin-list-places')).not.toBeInTheDocument();
  });

  it('a map with no profile issues no relationship read at all', async () => {
    serve({ rows: DATED_ROWS });
    renderPage([placesMap({ relationshipProfile: undefined })]);
    await settle();

    expect(screen.getByTestId('map-no-data-places')).toBeInTheDocument();
    expect(urls()).not.toContain('entities/relationship-types');
    expect(sectionUrls()).toEqual([]);
  });

  it.each([
    ['compact', 'h-[200px]', 'h-[420px]'],
    ['standard', 'h-[320px]', 'h-[520px]'],
    ['hero', 'h-[520px]', 'h-[720px]'],
  ] as const)('sizes a %s map, and its ⛶ is one step taller', async (size, collapsed, expanded) => {
    serve({ rows: DATED_ROWS });
    renderPage([placesMap({ style: { size } })]);

    const tile = await screen.findByTestId('map-tile-places');
    expect(tile).toHaveAttribute('data-map-size', size);
    expect(tile.className).toContain(collapsed);
    await userEvent.click(screen.getByTestId('map-expand-places'));
    expect(screen.getByTestId('map-tile-places').className).toContain(expanded);
    expect(screen.getByTestId('map-tile-places').className).not.toContain(collapsed);
  });
});

// The timeline's relationship source

describe('a relationship-sourced timeline', () => {
  it('draws a lane per counterpart, a bar per dated span and a marker per instant', async () => {
    serve({ rows: DATED_ROWS });
    renderPage([whenTimeline()]);

    const lanes = await screen.findByTestId('timeline-lane-list-when');
    expect(lanes).toHaveAttribute('data-lane-count', '3');
    // Earliest first: Stage A (2009), Studio B (2015), Backlot C (2018).
    expect(
      within(lanes)
        .getAllByRole('listitem')
        .map((lane) => lane.getAttribute('data-testid'))
    ).toEqual(['timeline-lane-when-loc-a', 'timeline-lane-when-loc-b', 'timeline-lane-when-loc-c']);

    const stageA = screen.getByTestId('timeline-lane-when-loc-a');
    expect(within(stageA).getByTestId('timeline-bar-when-rel-1')).toHaveAttribute(
      'data-category',
      'exterior'
    );
    expect(within(stageA).getByTestId('timeline-bar-when-rel-4')).toBeInTheDocument();
    expect(screen.getByTestId('timeline-bar-when-rel-2')).toHaveAttribute(
      'data-category',
      'interior'
    );
    expect(screen.getByTestId('timeline-marker-when-rel-3')).toHaveAttribute('data-kind', 'marker');
    // The scale spans 2009 → 2021, so its ticks fall inside it.
    expect(screen.getByTestId('timeline-tick-when-2010')).toBeInTheDocument();
    expect(screen.queryByTestId('timeline-tick-when-2008')).not.toBeInTheDocument();
    // The lane label is the counterpart, linked to its own view.
    expect(screen.getByTestId('timeline-lane-link-when-loc-b')).toHaveAttribute(
      'href',
      '/metadata/entities/loc-b'
    );
  });

  it('falls back to a createdAt strip with an authoring hint when no edge is dated', async () => {
    serve({
      rows: [
        depictsRow('rel-1', STAGE_A, { depictionScope: 'exterior' }, '2026-01-02T00:00:00Z'),
        depictsRow('rel-2', STUDIO_B, { depictionScope: 'interior' }, '2026-02-03T00:00:00Z'),
      ],
    });
    renderPage([whenTimeline()]);

    expect(await screen.findByTestId('timeline-undated-links-when')).toBeInTheDocument();
    expect(screen.getByTestId('timeline-no-edge-dates-when')).toHaveTextContent(
      'VIEW_RENDERER.TIMELINE_NO_EDGE_DATES'
    );
    expect(screen.queryByTestId('timeline-lanes-when')).not.toBeInTheDocument();
  });

  it('an empty relationship is the designed empty state, not a blank scale', async () => {
    serve({ rows: [] });
    renderPage([whenTimeline()]);

    expect(await screen.findByTestId('timeline-related-empty-when')).toBeInTheDocument();
    expect(screen.queryByTestId('timeline-lanes-when')).not.toBeInTheDocument();
  });
});

// The link bus, end to end

describe('linked sections move each other', () => {
  it('a timeline bar brushes the map pins and the cards, and clearing restores them', async () => {
    mockStyleUrl.current = '/v1/entities/maps/style-descriptor';
    serve({ rows: DATED_ROWS });
    renderPage([placesMap(), whenTimeline(), linkedCards()]);

    await screen.findByTestId('map-marker-places-1');
    const bar = await screen.findByTestId('timeline-bar-when-rel-2');
    expect(bar.tagName).toBe('BUTTON');

    await userEvent.click(bar);

    // Stage A's edges (2009–2012, 2021) all lie outside 2015–2016: dimmed. Studio B: not.
    expect(screen.getByTestId('map-marker-places-1')).toHaveAttribute('data-dimmed', 'true');
    expect(screen.getByTestId('map-marker-places-2')).toHaveAttribute('data-dimmed', 'false');
    expect(screen.getByTestId('map-brush-places')).toHaveTextContent(
      'VIEW_RENDERER.MAP_BRUSH_ACTIVE:1,2'
    );
    expect(screen.getByTestId('timeline-brush-when')).toBeInTheDocument();
    expect(bar).toHaveAttribute('aria-pressed', 'true');
    // The cards fade per EDGE.
    expect(screen.getByTestId('relationship-card-slot-rel-1')).toHaveAttribute(
      'data-outside-brush',
      'true'
    );
    expect(screen.getByTestId('relationship-card-slot-rel-2')).toHaveAttribute(
      'data-outside-brush',
      'false'
    );
    expect(screen.getByTestId('relationship-card-slot-rel-3')).toHaveAttribute(
      'data-outside-brush',
      'true'
    );

    await userEvent.click(screen.getByTestId('timeline-brush-clear-when'));

    expect(screen.getByTestId('map-marker-places-1')).toHaveAttribute('data-dimmed', 'false');
    expect(screen.queryByTestId('map-brush-places')).not.toBeInTheDocument();
    expect(screen.getByTestId('relationship-card-slot-rel-1')).toHaveAttribute(
      'data-outside-brush',
      'false'
    );
  });

  it('hovering a card raises its pin, and its ⌖ centres the map on it', async () => {
    mockStyleUrl.current = '/v1/entities/maps/style-descriptor';
    serve({ rows: DATED_ROWS });
    renderPage([placesMap(), linkedCards()]);

    await screen.findByTestId('map-marker-places-2');
    await userEvent.hover(screen.getByTestId('relationship-card-slot-rel-2'));
    expect(screen.getByTestId('map-marker-places-2')).toHaveAttribute('data-highlighted', 'true');
    expect(screen.getByTestId('map-marker-places-1')).toHaveAttribute('data-highlighted', 'false');

    // ⌖ only where it can move something: Backlot C has no coordinate.
    expect(screen.queryByTestId('relationship-card-pan-rel-3')).not.toBeInTheDocument();
    await userEvent.click(screen.getByTestId('relationship-card-pan-rel-2'));

    const map = screen.getByTestId('maplibre-map-stub');
    expect(map).toHaveAttribute('data-lat', String(PARIS.lat));
    expect(map).toHaveAttribute('data-lon', String(PARIS.lon));
    expect(Number(map.getAttribute('data-zoom'))).toBeGreaterThanOrEqual(11);
  });

  it('a pin in the map’s keyboard list publishes the highlight to the cards', async () => {
    serve({ rows: DATED_ROWS });
    renderPage([placesMap(), linkedCards()]);

    const pin = await screen.findByTestId('map-pin-button-places-1');
    act(() => pin.focus());
    expect(screen.getByTestId('relationship-card-slot-rel-1')).toHaveAttribute(
      'data-highlighted',
      'true'
    );
    // Both of Stage A's edges are its cards.
    expect(screen.getByTestId('relationship-card-slot-rel-4')).toHaveAttribute(
      'data-highlighted',
      'true'
    );
    expect(screen.getByTestId('relationship-card-slot-rel-2')).toHaveAttribute(
      'data-highlighted',
      'false'
    );
  });

  it('without a basemap no ⌖ is offered — there is nothing for it to move', async () => {
    serve({ rows: DATED_ROWS });
    renderPage([placesMap(), linkedCards()]);

    await screen.findByTestId('relationship-card-slot-rel-2');
    await settle();
    expect(screen.queryByTestId('relationship-card-pan-rel-2')).not.toBeInTheDocument();
  });

  it('linking: false takes a section off the bus in both directions', async () => {
    mockStyleUrl.current = '/v1/entities/maps/style-descriptor';
    serve({ rows: DATED_ROWS });
    renderPage([placesMap({ linking: false }), whenTimeline({ linking: false }), linkedCards()]);

    await screen.findByTestId('map-marker-places-2');
    // The map is not a pan target, so the cards offer no ⌖ …
    expect(screen.queryByTestId('relationship-card-pan-rel-2')).not.toBeInTheDocument();
    // … and a hovered card does not raise its pin.
    await userEvent.hover(screen.getByTestId('relationship-card-slot-rel-2'));
    expect(screen.getByTestId('map-marker-places-2')).toHaveAttribute('data-highlighted', 'false');
    // An unlinked timeline offers no brush: its bars are images, not buttons.
    const bar = screen.getByTestId('timeline-bar-when-rel-2');
    expect(bar.tagName).toBe('SPAN');
    expect(bar).toHaveAttribute('role', 'img');
  });
});

describe('a linked card wears its pin’s number while a map draws that pin', () => {
  const badge = (relationshipId: string) =>
    screen.queryByTestId(`relationship-card-pin-${relationshipId}`);

  it('shows the map’s own number and ring, and none for a place with no pin', async () => {
    mockStyleUrl.current = '/v1/entities/maps/style-descriptor';
    serve({ rows: DATED_ROWS });
    renderPage([placesMap(), linkedCards()]);

    await screen.findByTestId('map-marker-places-2');
    await waitFor(() => expect(badge('rel-2')).not.toBeNull());
    // Stage A is pin 1 on both of its edges' cards; Studio B is pin 2.
    expect(badge('rel-1')).toHaveTextContent('1');
    expect(badge('rel-4')).toHaveTextContent('1');
    expect(badge('rel-2')).toHaveTextContent('2');
    // The same face and category ring as the pin it names.
    expect(badge('rel-1')?.className).toContain('ring-ev-cat-1');
    expect(badge('rel-2')?.className).toContain('ring-ev-cat-2');
    expect(badge('rel-2')?.className).toContain('bg-ev-marker-ground');
    expect(badge('rel-2')).toHaveAttribute('title', 'VIEW_RENDERER.MAP_PIN_BADGE:2');
    // Backlot C has no coordinate, so there is no pin for its number to name.
    expect(badge('rel-3')).toBeNull();
  });

  it('shows no number without a basemap — the placeholder draws no pins', async () => {
    serve({ rows: DATED_ROWS });
    renderPage([placesMap(), linkedCards()]);

    await screen.findByTestId('map-tile-placeholder-places');
    await settle();
    expect(badge('rel-1')).toBeNull();
    expect(badge('rel-2')).toBeNull();
  });

  it('shows no number when no map on the page is linked to the cards', async () => {
    mockStyleUrl.current = '/v1/entities/maps/style-descriptor';
    serve({ rows: DATED_ROWS });
    renderPage([linkedCards()]);
    await screen.findByTestId('relationship-card-slot-rel-2');
    await settle();
    expect(badge('rel-2')).toBeNull();

    // Nor when the map is on the page but off the bus.
    cleanupAndRender([placesMap({ linking: false }), linkedCards()]);
    await screen.findByTestId('map-marker-places-2');
    await settle();
    expect(badge('rel-2')).toBeNull();
  });

  it('shows no number for pins merged into a cluster', async () => {
    mockStyleUrl.current = '/v1/entities/maps/style-descriptor';
    const TWIN = { id: 'loc-d', title: 'Stage D', geo: LONDON };
    serve({
      rows: [
        depictsRow('rel-a', STAGE_A, { depictionScope: 'exterior' }),
        depictsRow('rel-d', TWIN, { depictionScope: 'exterior' }),
        depictsRow('rel-b', STUDIO_B, { depictionScope: 'interior' }),
      ],
    });
    renderPage([placesMap(), linkedCards()]);

    // Stage A and Stage D share a point, so the map draws them as one cluster.
    await screen.findByTestId('map-marker-places-3');
    await waitFor(() => expect(badge('rel-b')).toHaveTextContent('3'));
    expect(screen.queryByTestId('map-marker-places-1')).not.toBeInTheDocument();
    expect(badge('rel-a')).toBeNull();
    expect(badge('rel-d')).toBeNull();
  });

  it('withdraws the numbers when the map leaves the page', async () => {
    mockStyleUrl.current = '/v1/entities/maps/style-descriptor';
    serve({ rows: DATED_ROWS });
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
    function Page() {
      const [mapShown, setMapShown] = useState(true);
      return (
        <QueryClientProvider client={client}>
          <LinkBusProvider scope={PAGE_ID}>
            <button type="button" onClick={() => setMapShown(false)}>
              hide map
            </button>
            {mapShown ? (
              <MapSection section={placesMap()} entityId={PAGE_ID} entity={PAGE_ENTITY} />
            ) : null}
            <RelationshipListSection
              section={linkedCards()}
              entityId={PAGE_ID}
              entity={PAGE_ENTITY}
            />
          </LinkBusProvider>
        </QueryClientProvider>
      );
    }
    render(<Page />);
    await waitFor(() => expect(badge('rel-2')).toHaveTextContent('2'));

    await userEvent.click(screen.getByRole('button', { name: 'hide map' }));
    expect(badge('rel-2')).toBeNull();
    expect(badge('rel-1')).toBeNull();
  });
});

/** Unmount whatever is rendered and render a fresh page — two layouts in one test. */
function cleanupAndRender(sections: ViewSectionDefinition[]) {
  cleanup();
  return renderPage(sections);
}
