/**
 * The page-open fan-out is parallel, and waterfalls are banned.
 *
 * This is the spec clause most likely to rot — a future `enabled:
 * !!someOtherQuery.data` would reintroduce a waterfall and nothing would notice.
 * So the parallelism is asserted, not commented:
 *
 * 1. all three page-open reads are issued before ANY of them resolves (deferred
 *    promises, so nothing can settle early and hide an ordering dependency);
 * 2. resolution and the context summary both complete while the entity payload
 *    is still pending — impossible if either were gated on the entity's data;
 * 3. no section read is issued in the first wave — sections are the only
 *    INTENTIONAL second wave, because which sections exist is data the resolved
 *    definition carries;
 * 4. the type-unknown cold-cache case is recorded honestly: with nothing cached,
 *    resolution necessarily follows the type discovery. That is the one wave the
 *    design explicitly permitted, and it is pinned as such rather than papered
 *    over;
 * 5. the priming itself is asserted, not assumed — `entityKeys.list(filters)` and
 *    `entityKeys.detail(id)` are disjoint keys, so `useEntities` seeding the detail
 *    cache is what makes the ordinary list→detail click a primed path at all.
 *
 * Resolve fixtures are ENVELOPED (`{data, meta}`) because that is what
 * `json_response` returns; a bare fixture would pin a contract that does not exist.
 */

import { act, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.fn();

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: (url: string) => mockGet(url) } };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));

vi.mock('../../components/LegacyEntityDetail', () => ({
  LegacyEntityDetail: () => <div data-testid="legacy-fallback" />,
}));

import { entityKeys, useEntities } from '../../api';
import { EntityViewRoute } from '../EntityViewRoute';

const ENTITY_ID = 'ent-1';

/** The `{data, meta}` envelope `json_response` always writes. */
function envelope<T>(payload: T) {
  return { data: payload, meta: { requestId: 'req-test', timestamp: '2024-01-01T00:00:00Z' } };
}

const RESOLVED = envelope({
  entityType: 'person',
  scope: 'tenant',
  version: 3,
  rung: 'tenant',
  body: {
    schemaVersion: '1',
    entityTypeId: 'person',
    sections: [{ id: 'sec-1', component: 'metadata-table', label: 'Details' }],
  },
});

const SUMMARY = envelope({
  entityId: ENTITY_ID,
  entityType: 'person',
  view: { entityType: 'person', scope: 'tenant', version: 3, rung: 'tenant' },
  counts: { relationships: [], assets: { total: 0, byType: [] } },
  ancestry: [],
  actions: {},
});

const ENTITY = { data: { entityId: ENTITY_ID, entityTypeId: 'person', name: 'Ada Lovelace' } };

/**
 * A definition whose FIRST section is a `map` binding a field — i.e. inside
 * `EAGER_SECTION_COUNT`, so the card mounts during page open rather than behind the
 * intersection observer. The map's capability read is the one this file has to be able
 * to see, and it only exists for a map that binds something.
 */
const WITH_MAP = envelope({
  entityType: 'person',
  scope: 'tenant',
  version: 3,
  rung: 'tenant',
  body: {
    schemaVersion: '1',
    entityTypeId: 'person',
    sections: [
      {
        id: 'map',
        component: 'map',
        label: 'Location',
        bindings: { fields: ['coordinate'] },
      },
    ],
  },
});

/** The effective capabilities document, classifying the bound field for this type. */
const MAP_CAPABILITIES = {
  resolvableTypes: { person: { keys: { coordinate: { type: 'geoPoint' } } } },
};

/** `GET entities/types` — the shared catalog the header's identity chip reads. */
const TYPES = envelope({
  items: [
    {
      id: 'person',
      displayName: 'Person',
      pluralDisplayName: 'People',
      icon: 'user',
      origin: 'system',
      presentation: null,
    },
  ],
  pagination: { nextCursor: null, hasMore: false, pageSize: 1 },
});

/** A promise whose settling this test controls. */
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

/**
 * Let every read that CAN settle settle, leaving the deliberately-held ones held.
 *
 * For asserting that a request was NOT issued: an absence only means something after the
 * moment the request would have arrived.
 */
async function settle(turns = 3): Promise<void> {
  for (let turn = 0; turn < turns; turn += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

/**
 * Which read a URL is.
 *
 * `'types'` is the shared entity-TYPE CATALOG (`GET entities/types`), which Story
 * 1.11's header identity reads. It is deliberately its own kind rather than being
 * lumped in with `'entity'`: it is not a page-open read at all — it is a
 * page-independent, 5-minute-cached catalog shared with the entities list screen,
 * issued only once the header renders (i.e. after resolution answers) and never
 * gated on another query's data. Naming it keeps the three-read fan-out assertions
 * about the three reads they are actually about.
 *
 * `'relationship-types'` is the SECOND such catalog (`GET
 * entities/relationship-types`), read by `ContentRegion`: a
 * relationship section reads ONE direction, and its jump-chip badge has to count
 * that same half, so the badge needs the catalog the direction is derived from. It
 * has the identical properties — shared with the link dialog and the relationship
 * sections, 5-minute-cached, page-independent, issued only after resolution answers,
 * never gated on another query's data.
 *
 * `'capabilities'` is the effective schema-capabilities document (`GET
 * schemas/capabilities?effective=true`), read by a `map` section that
 * binds fields — it classifies a bare field name as `geoPoint` for an entity type. It is
 * NOT lumped in with the two catalogs above and NOT excluded from the page-open sets: it
 * is the newest read in the feature, it is the one a bound map in an EAGER slot could
 * turn into a fourth page-open request, and the rows below name it explicitly in both
 * directions.
 *
 * **The fallthrough THROWS.** It used to `return 'entity'`, which is why the fourth read
 * was invisible here: `schemas/capabilities?effective=true` fell through every arm and
 * was reported as a second entity read, so the exact-set assertions stayed green with it
 * in flight. An unrecognised URL is precisely the thing this file exists to notice, so it
 * fails instead of being filed under a legitimate kind.
 */
function kindOf(
  url: string
):
  | 'resolve'
  | 'summary'
  | 'entity'
  | 'section'
  | 'types'
  | 'relationship-types'
  | 'capabilities'
  | 'evidence'
  | 'faces'
  | 'face-appearances'
  | 'face-collection'
  | 'voiceprint-settings'
  | 'rollups' {
  if (url.startsWith('entity-views/resolve')) return 'resolve';
  if (url === 'entities/types') return 'types';
  if (url === 'entities/relationship-types') return 'relationship-types';
  if (url.startsWith('schemas/capabilities')) return 'capabilities';
  // The tenant's face-index catalog (tenant-face-indexes Req 7.6). Keyed with no
  // entity id and cached for five minutes, so it is a CATALOG read like
  // `entities/types` — one per session, not one per page. It is matched here,
  // ABOVE the bare-`entities/{id}` arm, because `entities/face-collection` fits
  // that arm's shape exactly and would otherwise be miscounted as an entity read.
  if (url === 'entities/face-collection') return 'face-collection';
  // The tenant voiceprint switch the evidence panel reads: no
  // entity id, cached for five minutes, so a catalog read like `face-collection`, and
  // matched above the bare-`entities/{id}` arm for the same reason.
  if (url === 'entities/settings/voiceprints') return 'voiceprint-settings';
  // The three per-entity identity reads the rail's governance panels issue for a person:
  // evidence bindings (person-evidence-bindings F4), the stored face templates
  // (tenant-face-indexes) and the appearance rollups. All three fire alongside the
  // rail — page-independent of the view definition — so they join the page-open set only
  // when the entity's TYPE is already known to be person (the cache-primed row).
  if (/^entities\/[^/?]+\/evidence$/.test(url)) return 'evidence';
  if (/^entities\/[^/?]+\/faces$/.test(url)) return 'faces';
  // The face panel's sources, recurring faces and "Seen in": a fourth
  // per-entity identity read, paged, issued by FaceProfileSection beside the stored faces.
  if (/^entities\/[^/?]+\/faces\/appearances\?/.test(url)) return 'face-appearances';
  if (/^entities\/[^/?]+\/rollups$/.test(url)) return 'rollups';
  if (url.includes('/sections/')) return 'section';
  if (url.endsWith('/context-summary')) return 'summary';
  // `entities/{id}` and nothing else. Every other shape is a read this file has not been
  // told about, and silently aliasing one to a known kind is how a new page-open request
  // hides from an exact-set assertion.
  if (/^entities\/[^/?]+$/.test(url)) return 'entity';
  throw new Error(
    `unrecognised read: "${url}". Add an arm to kindOf and name it in the exact-set assertions.`
  );
}

const kinds = () => mockGet.mock.calls.map(([url]) => kindOf(url));

/** The page-independent catalogs — shared, cached, and never page-open reads. */
const CATALOG_KINDS: readonly string[] = [
  'types',
  'relationship-types',
  'face-collection',
  'voiceprint-settings',
];

function makeClient() {
  return new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
}

const CACHED_ENTITY = {
  id: ENTITY_ID,
  entityTypeId: 'person',
  name: 'Ada Lovelace',
  metadata: {},
  status: 'active',
  assetCount: 0,
  relationshipCount: 0,
  createdAt: '',
  createdBy: '',
  updatedAt: '',
  updatedBy: '',
};

/**
 * Put an entity in the detail cache — the state every primed path arrives in:
 * the ordinary list→detail click (`useEntities` seeds `entityKeys.detail(id)` for
 * each row it maps — asserted separately below, because the list and detail keys
 * are disjoint and the seeding is what makes the claim true), a post-mutation
 * navigation, a same-session revisit inside `gcTime`, or a pivot off the legacy
 * screen. This is what lets resolution fire in the same tick instead of waiting on
 * the entity payload.
 */
function primeEntityCache(client: QueryClient, options?: { stale?: boolean }) {
  client.setQueryData(entityKeys.detail(ENTITY_ID), CACHED_ENTITY);
  // "Warm but stale" — a return visit whose cached entity is past its
  // staleTime. The type is known synchronously AND the payload refetches, so all
  // three reads are genuinely in flight at once. A fresh cache entry issues no
  // entity request at all (asserted separately below).
  if (options?.stale) {
    void client.invalidateQueries({ queryKey: entityKeys.detail(ENTITY_ID) });
  }
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('page-open fan-out', () => {
  it('issues all three reads before any of them resolves', async () => {
    const resolveView = deferred<unknown>();
    const summary = deferred<unknown>();
    const entity = deferred<unknown>();
    mockGet.mockImplementation((url: string) => {
      const kind = kindOf(url);
      if (kind === 'resolve') return resolveView.promise;
      if (kind === 'summary') return summary.promise;
      return entity.promise;
    });

    const client = makeClient();
    primeEntityCache(client, { stale: true });
    render(
      <QueryClientProvider client={client}>
        <EntityViewRoute entityId={ENTITY_ID} />
      </QueryClientProvider>
    );

    // Nothing has settled, yet all three are in flight — so none of them waited
    // for another's result.
    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(3));
    expect([...kinds()].sort()).toEqual(['entity', 'resolve', 'summary']);

    resolveView.resolve(RESOLVED);
    summary.resolve(SUMMARY);
    entity.resolve(ENTITY);
    await waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());
  });

  it('resolves and renders while the entity payload is still pending', async () => {
    const entity = deferred<unknown>();
    mockGet.mockImplementation((url: string) => {
      const kind = kindOf(url);
      if (kind === 'resolve') return Promise.resolve(RESOLVED);
      if (kind === 'summary') return Promise.resolve(SUMMARY);
      // Never resolves: an `enabled` chain on the entity's data would hang here.
      return entity.promise;
    });

    const client = makeClient();
    primeEntityCache(client);
    render(
      <QueryClientProvider client={client}>
        <EntityViewRoute entityId={ENTITY_ID} />
      </QueryClientProvider>
    );

    await waitFor(() => expect(screen.getByTestId('view-section-sec-1')).toBeInTheDocument());
    entity.resolve(ENTITY);
  });

  it('issues no section read in the first wave (sections are the only second wave)', async () => {
    const resolveView = deferred<unknown>();
    mockGet.mockImplementation((url: string) => {
      const kind = kindOf(url);
      if (kind === 'resolve') return resolveView.promise;
      if (kind === 'summary') return Promise.resolve(SUMMARY);
      return Promise.resolve(ENTITY);
    });

    const client = makeClient();
    primeEntityCache(client, { stale: true });
    render(
      <QueryClientProvider client={client}>
        <EntityViewRoute entityId={ENTITY_ID} />
      </QueryClientProvider>
    );

    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(3));
    // Which sections exist is data the definition carries, so a section read in
    // the first wave would be a guess.
    expect(kinds()).not.toContain('section');
    resolveView.resolve(RESOLVED);
    await waitFor(() => expect(screen.getByTestId('view-section-sec-1')).toBeInTheDocument());
  });

  it('fires resolution in the same wave when the entity type is cache-primed', async () => {
    mockGet.mockImplementation((url: string) => {
      const kind = kindOf(url);
      if (kind === 'resolve') return Promise.resolve(RESOLVED);
      if (kind === 'summary') return Promise.resolve(SUMMARY);
      return Promise.resolve(ENTITY);
    });

    const client = makeClient();
    primeEntityCache(client);
    render(
      <QueryClientProvider client={client}>
        <EntityViewRoute entityId={ENTITY_ID} />
      </QueryClientProvider>
    );

    await waitFor(() => expect(screen.getByTestId('view-section-sec-1')).toBeInTheDocument());
    // The resolve URL carries the primed type — it never needed the payload. A
    // FRESH cache entry also means the entity request is never issued at all,
    // which is the best case, not a missing read.
    const resolveUrl = mockGet.mock.calls.find(([url]) => kindOf(url) === 'resolve')?.[0];
    expect(resolveUrl).toBe('entity-views/resolve?entityType=person');
    /*
      The PAGE-OPEN reads are still just these two. `types` also fires (the header
      renders once resolution answers) and is excluded on purpose — see `kindOf`.

      `relationship-types` is NOT here, and that is the second thing this exact set
      pins: this definition is a single metadata table, so no badge on the page can
      derive a direction and `ContentRegion` subscribes to the catalog without
      fetching it. A page that DOES carry a countable relationship section is the row
      below. Asserted as an exact set either way, so a new per-entity read cannot slip
      in unnoticed.

      `evidence` joined the set with person-evidence-bindings F4: the entity's type
      is cache-primed as `person` here, so the rail mounts `EvidenceSection` in the
      first wave and its read fires alongside `summary`. It is a per-entity read and
      is deliberately IN the exact set rather than excluded like the catalogs — this
      file exists to notice page-open cost, and the panel's read is real page-open
      cost on every person page.

      `faces` joined it the same way and for the same reason (tenant-face-indexes), and
      `rollups` after it (appearances): the rail mounts all three governance panels, so
      a person page opens with THREE per-entity identity reads (four with the face panel's
      `face-appearances`). That is the real cost of the
      panels and it is deliberately visible here rather than excluded. `face-collection` is
      the other kind of thing — the tenant's face-index catalog, keyed with no entity id and
      cached for five minutes, so it is excluded below with `types` rather than counted as
      per-page cost.
    */
    expect([...kinds()].sort()).toEqual([
      'evidence',
      'face-appearances',
      'face-collection',
      'faces',
      'resolve',
      'rollups',
      'summary',
      'types',
      'voiceprint-settings',
    ]);
    expect(
      kinds()
        .filter((kind) => !CATALOG_KINDS.includes(kind))
        .sort()
    ).toEqual(['evidence', 'face-appearances', 'faces', 'resolve', 'rollups', 'summary']);
  });

  /**
   * The other half of the gate above: a page whose bands DO hold a derived-direction
   * relationship section still reads the catalog, because its badge counts one half
   * and needs to know which.
   *
   * Both rows use the same primed cache and the same handlers, so the only thing
   * that differs is the definition — which is what makes the gate observable rather
   * than a property of the fixture.
   */
  it('reads the relationship catalog when a band holds a countable relationship section', async () => {
    const withRelationship = envelope({
      entityType: 'person',
      scope: 'tenant',
      version: 3,
      rung: 'tenant',
      body: {
        schemaVersion: '1',
        entityTypeId: 'person',
        groups: [{ id: 'related', label: 'Related' }],
        sections: [
          { id: 'sec-1', component: 'metadata-table', label: 'Details' },
          {
            id: 'sec-2',
            component: 'relationship-table',
            label: 'Credits',
            placement: { group: 'related' },
            relationshipProfile: { relationshipType: 'performedIn' },
          },
        ],
      },
    });
    mockGet.mockImplementation((url: string) => {
      const kind = kindOf(url);
      if (kind === 'resolve') return Promise.resolve(withRelationship);
      if (kind === 'summary') return Promise.resolve(SUMMARY);
      if (kind === 'relationship-types') {
        return Promise.resolve(
          envelope({ items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 0 } })
        );
      }
      if (kind === 'section') {
        return Promise.resolve({
          data: { items: [], pagination: { nextCursor: null, hasMore: false, pageSize: 6 } },
          meta: { summary: { total: 0 } },
        });
      }
      return Promise.resolve(ENTITY);
    });

    const client = makeClient();
    primeEntityCache(client);
    render(
      <QueryClientProvider client={client}>
        <EntityViewRoute entityId={ENTITY_ID} />
      </QueryClientProvider>
    );

    await waitFor(() => expect(kinds()).toContain('relationship-types'));
    // Still not a page-open read: the two id-only reads are the whole first wave.
    expect(
      kinds()
        .filter((kind) => !CATALOG_KINDS.includes(kind) && kind !== 'section')
        .sort()
    ).toEqual(['evidence', 'face-appearances', 'faces', 'resolve', 'rollups', 'summary']);
  });

  /**
   * The type catalog is not a fourth page-open read.
   *
   * It is the shared 5-minute-cached catalog the entities list already loads, and
   * the header's identity chip needs it for the type's LABEL and ICON. What must
   * stay true is that resolution never waits on it: a `resolve` issued only after
   * `types` answered would be a new waterfall wearing a catalog's clothes.
   */
  it('never gates resolution on the type catalog', async () => {
    const types = deferred<unknown>();
    mockGet.mockImplementation((url: string) => {
      const kind = kindOf(url);
      if (kind === 'resolve') return Promise.resolve(RESOLVED);
      if (kind === 'summary') return Promise.resolve(SUMMARY);
      // Never settles: anything gated on the catalog hangs here.
      if (kind === 'types') return types.promise;
      return Promise.resolve(ENTITY);
    });

    const client = makeClient();
    primeEntityCache(client);
    render(
      <QueryClientProvider client={client}>
        <EntityViewRoute entityId={ENTITY_ID} />
      </QueryClientProvider>
    );

    // The page renders — sections and the header's own title — with the catalog
    // still in flight. The title is asserted by TEXT, not by presence: a blank
    // `<h1>` satisfies `toBeInTheDocument`, and a blank `<h1>` is exactly what a
    // title genuinely gated on the catalog would look like.
    await waitFor(() => expect(screen.getByTestId('view-section-sec-1')).toBeInTheDocument());
    expect(screen.getByTestId('entity-view-page-header')).toBeInTheDocument();
    expect(screen.getByTestId('entity-view-title')).toHaveTextContent('Ada Lovelace');
    types.resolve(TYPES);
  });

  /**
   * `map` section is the feature's newest read, and it is the one that could
   * turn into a fourth PAGE-OPEN request: `EAGER_SECTION_COUNT` is 2, so a map in the
   * first two slots mounts during page open, and a bound one classifies its fields against
   * `schemas/capabilities?effective=true`.
   *
   * Two things had to change before this file could see it at all: `kindOf` had no arm for
   * that URL (it fell through to `'entity'`, so the read was reported as a second entity
   * read), and no fixture here had a map section. Both are fixed, and the read is now
   * HELD until the entity lands — it cannot inform anything sooner, since the
   * classification only ever decides what to do with the entity's own metadata.
   *
   * The row asserts both directions, because the first half alone would also pass on an
   * implementation that never read capabilities at all.
   */
  it('holds a bound map section’s capabilities read out of the page-open wave', async () => {
    const entity = deferred<unknown>();
    mockGet.mockImplementation((url: string) => {
      const kind = kindOf(url);
      if (kind === 'resolve') return Promise.resolve(WITH_MAP);
      if (kind === 'summary') return Promise.resolve(SUMMARY);
      if (kind === 'types') return Promise.resolve(TYPES);
      if (kind === 'capabilities') return Promise.resolve(envelope(MAP_CAPABILITIES));
      return entity.promise;
    });

    const client = makeClient();
    render(
      <QueryClientProvider client={client}>
        <EntityViewRoute entityId={ENTITY_ID} />
      </QueryClientProvider>
    );

    // The card is MOUNTED — it is section one, and its tile does not wait for the
    // entity — while the entity read is still in flight.
    await waitFor(() => expect(screen.getByTestId('map-card-map')).toBeInTheDocument());
    await settle();
    expect(kinds()).not.toContain('capabilities');
    // The exact set: the two id-only reads, resolution behind them, and the type
    // catalog. `evidence` is here because the RESOLVE answered `person` in this
    // row's arrangement, which mounts the rail (and its evidence panel) before
    // the entity payload lands — the panel needs only the id.
    expect([...kinds()].sort()).toEqual([
      'entity',
      'evidence',
      'face-appearances',
      'face-collection',
      'faces',
      'resolve',
      'rollups',
      'summary',
      'types',
      'voiceprint-settings',
    ]);

    // Held, not dropped: the read arrives once there is metadata to classify.
    entity.resolve(ENTITY);
    await waitFor(() => expect(kinds()).toContain('capabilities'));
    expect(kinds().filter((kind) => kind === 'capabilities')).toHaveLength(1);
  });

  /**
   * The primed-cache counterpart, with the whole read set NAMED.
   *
   * A primed detail entry means the entity payload is available synchronously, so the
   * gate above is already satisfied at first paint and the classification read joins the
   * opening burst. That is the honest position — there is nothing left to wait for — and
   * it is named here rather than filtered out, so a future read cannot arrive unnoticed
   * in the same window.
   */
  it('names the capabilities read in the exact set when the entity is already primed', async () => {
    mockGet.mockImplementation((url: string) => {
      const kind = kindOf(url);
      if (kind === 'resolve') return Promise.resolve(WITH_MAP);
      if (kind === 'summary') return Promise.resolve(SUMMARY);
      if (kind === 'types') return Promise.resolve(TYPES);
      if (kind === 'capabilities') return Promise.resolve(envelope(MAP_CAPABILITIES));
      return Promise.resolve(ENTITY);
    });

    const client = makeClient();
    primeEntityCache(client);
    render(
      <QueryClientProvider client={client}>
        <EntityViewRoute entityId={ENTITY_ID} />
      </QueryClientProvider>
    );

    await waitFor(() => expect(screen.getByTestId('map-card-map')).toBeInTheDocument());
    await settle();
    // No `entity` read: a FRESH cache entry serves the payload outright, which is the
    // best case rather than a missing read (the row above pins that separately). So the
    // whole set is resolution, the summary, the type catalog — and the classification.
    expect([...kinds()].sort()).toEqual([
      'capabilities',
      'evidence',
      'face-appearances',
      'face-collection',
      'faces',
      'resolve',
      'rollups',
      'summary',
      'types',
      'voiceprint-settings',
    ]);
    // Still no waterfall and still no section read: the definition carries one map.
    expect(kinds()).not.toContain('section');
  });

  /**
   * The recorded exception, and it really is the cold path: a deep link or hard
   * refresh, or a cross-feature pivot that never touched the entity list (asset
   * detail → Open entity). The entity type is genuinely unknown at first paint, so
   * resolution follows the two reads that only need the entity id. This is the
   * type-unknown second wave the design permitted; it is pinned here so a
   * regression the other way (a first-wave resolve with a GUESSED type) also fails.
   */
  it('deep link with a cold cache: resolution follows type discovery, and only then', async () => {
    const summary = deferred<unknown>();
    const entity = deferred<unknown>();
    mockGet.mockImplementation((url: string) => {
      const kind = kindOf(url);
      if (kind === 'resolve') return Promise.resolve(RESOLVED);
      if (kind === 'summary') return summary.promise;
      return entity.promise;
    });

    const client = makeClient();
    render(
      <QueryClientProvider client={client}>
        <EntityViewRoute entityId={ENTITY_ID} />
      </QueryClientProvider>
    );

    // First wave: the two id-only reads. No resolve — the type is not known and
    // is never guessed.
    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(2));
    expect([...kinds()].sort()).toEqual(['entity', 'summary']);

    // Either read teaches the type; whichever answers first unblocks resolution,
    // so the two are still not ordered relative to each other.
    summary.resolve(SUMMARY);
    await waitFor(() => expect(kinds()).toContain('resolve'));
    entity.resolve(ENTITY);
    await waitFor(() => expect(screen.getByTestId('view-section-sec-1')).toBeInTheDocument());
  });
});

/**
 * The priming the fan-out depends on.
 *
 * `entityKeys.list(filters)` and `entityKeys.detail(id)` are DISJOINT keys, so a
 * list fetch does not populate a detail entry by itself — before this seed, the
 * ordinary list→detail click took the cold two-wave path even though the type was
 * already on screen. The list and the detail endpoint serialize the same model
 * server-side (`EntityDetailResponse.from_item` in both routes), so the seeded row
 * is a complete record, not a partial one.
 */
describe('list → detail priming', () => {
  const LIST_PAYLOAD = {
    data: {
      items: [
        { entityId: ENTITY_ID, entityTypeId: 'person', name: 'Ada Lovelace' },
        { entityId: 'ent-2', entityTypeId: 'organization', name: 'Analytical Engine Co' },
      ],
      pagination: { nextCursor: null, hasMore: false, pageSize: 25 },
    },
  };

  it('seeds the detail cache from the list, so the click path is primed', async () => {
    mockGet.mockResolvedValue(LIST_PAYLOAD);
    const client = makeClient();

    function ListProbe() {
      useEntities();
      return null;
    }
    render(
      <QueryClientProvider client={client}>
        <ListProbe />
      </QueryClientProvider>
    );

    await waitFor(() =>
      expect(client.getQueryData(entityKeys.detail(ENTITY_ID))).toMatchObject({
        id: ENTITY_ID,
        entityTypeId: 'person',
      })
    );
    expect(client.getQueryData(entityKeys.detail('ent-2'))).toMatchObject({
      entityTypeId: 'organization',
    });
  });

  it('seeds it as already-stale, so the authoritative detail read still happens', async () => {
    mockGet.mockResolvedValue(LIST_PAYLOAD);
    const client = makeClient();

    function ListProbe() {
      useEntities();
      return null;
    }
    render(
      <QueryClientProvider client={client}>
        <ListProbe />
      </QueryClientProvider>
    );

    await waitFor(() => expect(client.getQueryData(entityKeys.detail(ENTITY_ID))).toBeDefined());
    // The seed buys a synchronous entity TYPE, never a substitute for the read:
    // `updatedAt: 0` means `useEntity` refetches on mount rather than serving it.
    const state = client.getQueryState(entityKeys.detail(ENTITY_ID));
    expect(state?.dataUpdatedAt).toBe(0);
  });

  it('never clobbers an entry the detail read already owns', async () => {
    mockGet.mockResolvedValue(LIST_PAYLOAD);
    const client = makeClient();
    client.setQueryData(entityKeys.detail(ENTITY_ID), {
      ...CACHED_ENTITY,
      name: 'Authoritative name',
    });

    function ListProbe() {
      useEntities();
      return null;
    }
    render(
      <QueryClientProvider client={client}>
        <ListProbe />
      </QueryClientProvider>
    );

    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    await waitFor(() => expect(client.getQueryData(entityKeys.detail('ent-2'))).toBeDefined());
    expect(client.getQueryData(entityKeys.detail(ENTITY_ID))).toMatchObject({
      name: 'Authoritative name',
    });
  });
});
