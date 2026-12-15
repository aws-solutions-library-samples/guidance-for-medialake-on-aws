/**
 * The header, the rail's identity content and the stacked header, RENDERED.
 *
 * Integration rather than unit: `headerBindings.test.ts`, `ancestry.test.ts` and
 * `headerAffordances.test.ts` already pin the algebra, so what is worth asserting
 * here is the DOM it produces — which elements exist, which are gated, and above all
 * WHERE they sit relative to `entity-view-content-region`, which is the invariant
 * most likely to break silently.
 *
 * Real QueryClient, real hooks, real registry. Only the HTTP layer, the logger, i18n,
 * the router's `Link` and the legacy screen are stubbed.
 *
 * **Every fixture is ENVELOPED** (`{data, meta}`) at the transport boundary, because
 * `json_response` always wraps — including `entities/types`, whose payload is a
 * `paginated_response` list envelope rather than a bare array.
 */

import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.fn();
const mockPost = vi.fn();

const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));

vi.mock('@/utils/logger', () => ({ logger: mockLogger }));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (url: string) => mockGet(url),
      // The workflow launch. NOT `importOriginal`'s post: a launch that reached the real
      // client would try to start a pipeline from a unit test.
      post: (url: string, payload: unknown) => mockPost(url, payload),
    },
  };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));

/**
 * The stacked header now renders the REAL interactive location map on its right.
 * MapLibre needs WebGL, which jsdom lacks, and this
 * suite is about the header's DOM/layout — not tile rendering — so `MapTile` is stubbed
 * to a prop-recording placeholder and `getMapStyleUrl` returns a fixed proxy URL so the
 * map's "configured basemap" precondition is met for a coordinate-bearing entity.
 */
vi.mock('../support/MapTile', () => ({
  // The header passes ONE anchor marker and the VIEW centre; the stub records the view
  // (which, for a place with no extent, is the point itself).
  MapTile: (props: { center: { lat: number; lon: number } }) => (
    <div
      data-testid="maplibre-map-stub"
      data-lat={String(props.center.lat)}
      data-lon={String(props.center.lon)}
    />
  ),
}));

vi.mock('@/config/awsConfig', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/config/awsConfig')>();
  return { ...actual, getMapStyleUrl: () => '/v1/entities/maps/style-descriptor' };
});

/**
 * `Link` needs a mounted router. Stubbed to a plain anchor whose `href` records the
 * route + params it was given, so "every crumb links to the target's RESOLVED view"
 * is assertable without a `RouterProvider` — the same stub shape
 * `NamespaceCard.test.tsx` and the templates suites use.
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
    /*
      `search` is serialized, not dropped. The stub used to ignore it, which made every
      deep-link assertion through it VACUOUS: `WorkflowLaunchStatus` passes the execution id
      in `search`, so a row asserting `href` contained it would have been red for a reason
      that had nothing to do with the component, and a row asserting only the path would have
      passed for a component that forgot the id entirely.

      Undefined values are omitted, matching the real router — a `?executionId=undefined`
      would be a deep link to nothing.
    */
    const query = new URLSearchParams(
      Object.entries(search ?? {})
        .filter(([, value]) => value !== undefined && value !== null)
        .map(([key, value]) => [key, String(value)])
    ).toString();
    const path = to.replace('$entityId', params?.entityId ?? '');
    return (
      <a href={query ? `${path}?${query}` : path} {...rest}>
        {children}
      </a>
    );
  },
}));

const featurePlayerProps = vi.hoisted(() => ({ calls: [] as Array<Record<string, unknown>> }));
vi.mock('../FeatureMediaPlayer', () => ({
  FeatureMediaPlayer: (
    props: Record<string, unknown> & { renderFrame: (p: unknown) => unknown }
  ) => {
    featurePlayerProps.calls.push(props);
    return (
      <div data-testid="feature-media-player-stub">
        {props.renderFrame(<span data-testid="feature-player-surface" />) as React.ReactNode}
      </div>
    );
  },
}));

vi.mock('../../components/LegacyEntityDetail', () => ({
  LegacyEntityDetail: ({ entityId }: { entityId: string }) => (
    <div data-testid="legacy-fallback">{entityId}</div>
  ),
}));

import { EntityViewRoute } from '../EntityViewRoute';
import { HeaderActions } from '../HeaderActions';
import { ViewSurfaceProvider } from '../ViewSurfaceContext';
import {
  ENTITY_ID,
  SERVER_ACTIONS_NONE,
  actionSlot,
  apiError,
  body,
  entityTypes,
  envelope,
  installDriveableObserver,
  resolved,
  summaryDoc,
} from './viewFixtures';
import type { ContextSummary } from '../../api';
import type { ViewDefinitionBody } from '../types';

// Harness

interface RouteOptions {
  definition: ViewDefinitionBody;
  /** Raw entity payload fields, merged onto the default person. */
  entity?: Record<string, unknown>;
  summary?: Partial<ContextSummary>;
  types?: ReturnType<typeof entityTypes>;
  /**
   * The effective capabilities document. Defaults to DENY-BY-DEFAULT (`{}` grants),
   * the real shape for a caller who holds none — so a row that needs the key-art
   * chip enabled has to state the grant, which is the gate the WRITE is enforced by.
   */
  capabilities?: Record<string, { write?: boolean; promote?: boolean; rollback?: boolean }>;
  /** Effective capabilities `resolvableTypes` — geo classification for the map arm. */
  resolvableTypes?: Record<
    string,
    { keys?: Record<string, { type?: string; editable?: boolean }> }
  >;
}

function route({
  definition,
  entity,
  summary,
  types,
  capabilities,
  resolvableTypes,
}: RouteOptions) {
  const entityPayload = envelope({
    entityId: ENTITY_ID,
    entityTypeId: 'person',
    name: 'Ada Lovelace',
    ...entity,
  });
  mockGet.mockImplementation((url: string) => {
    if (url.startsWith('entity-views/resolve')) {
      return Promise.resolve(envelope(resolved(definition)));
    }
    if (url === 'entities/types') {
      return Promise.resolve(
        types ??
          entityTypes([
            { id: 'person', displayName: 'Person', pluralDisplayName: 'People', icon: 'user' },
          ])
      );
    }
    if (url.endsWith('/context-summary')) {
      return Promise.resolve(envelope(summaryDoc(summary)));
    }
    if (url.startsWith('schemas/capabilities')) {
      return Promise.resolve(
        envelope({
          resolvableTypes: resolvableTypes ?? {},
          metadataNamespaces: capabilities ?? {},
        })
      );
    }
    return Promise.resolve(entityPayload);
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

const awaitHeader = () =>
  waitFor(() => expect(screen.getByTestId('entity-view-page-header')).toBeInTheDocument());

/** The catalog is a second-wave read; wait for the chip to carry its authored label. */
const awaitCatalog = () =>
  waitFor(() => expect(screen.getByTestId('entity-view-type-chip')).toHaveTextContent('Person'));

const RAIL_ONLY = body({ sections: [{ id: 'body-1', component: 'timeline' }] });

beforeEach(() => {
  vi.clearAllMocks();
  installDriveableObserver();
});

// The containment invariant (LCP attribution) — the one most likely to rot

describe('header elements are SIBLINGS of the content region, never children', () => {
  /**
   * `observeContentRegionLcp` attributes LCP by DOM CONTAINMENT, and the LCP target
   * is the *content* region. A header nested inside that element would make the
   * metric measure header text; the stacked header would make it measure a 190px
   * photo, which is exactly the kind of element that wins an LCP.
   *
   * Asserted NEGATIVELY, in both arrangements, because the failure mode is a page
   * that looks completely correct.
   */
  it('keeps the page header row outside the content region in the rail arrangement', async () => {
    route({ definition: RAIL_ONLY });
    renderRoute();
    await awaitHeader();

    const region = screen.getByTestId('entity-view-content-region');
    const header = screen.getByTestId('entity-view-page-header');
    expect(region).not.toContainElement(header);
    expect(header).not.toContainElement(region);
    // And it precedes the region, so the reading order is header → content.
    expect(header.compareDocumentPosition(region) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('keeps the page header row AND the stacked header outside it in the stacked arrangement', async () => {
    route({
      definition: body({
        arrangement: 'stacked',
        sections: [{ id: 'body-1', component: 'timeline' }],
      }),
    });
    renderRoute();
    await awaitHeader();

    const region = screen.getByTestId('entity-view-content-region');
    for (const testId of ['entity-view-page-header', 'entity-view-stacked-header']) {
      expect(region, testId).not.toContainElement(screen.getByTestId(testId));
    }
    // The photo specifically — the element that would otherwise win the LCP.
    expect(region).not.toContainElement(screen.getByTestId('entity-view-stacked-photo'));
  });

  it('keeps the rail identity content outside the content region too', async () => {
    route({ definition: RAIL_ONLY });
    renderRoute();
    await awaitHeader();

    const region = screen.getByTestId('entity-view-content-region');
    expect(region).not.toContainElement(screen.getByTestId('entity-view-rail-identity'));
    expect(screen.getByTestId('entity-view-identity-rail')).toContainElement(
      screen.getByTestId('entity-view-rail-identity')
    );
  });
});

// Zero header configuration

describe('zero header configuration pre-binds from the Presentation Block', () => {
  it('takes title, subtitle and thumbnail from the block when the definition configures none', async () => {
    route({
      // NOTE: no `header` key at all — the AC's "zero header configuration".
      definition: body({ sections: [] }),
      entity: {
        name: 'Ada Lovelace',
        metadata: {
          fullName: 'Augusta Ada King',
          role: 'Mathematician',
          headshot: 'https://cdn/ada.jpg',
        },
      },
      types: entityTypes([
        {
          id: 'person',
          displayName: 'Person',
          icon: 'user',
          presentation: {
            titleField: 'fullName',
            subtitleField: 'role',
            thumbnailField: 'headshot',
          },
        },
      ]),
    });
    renderRoute();
    await awaitHeader();

    // The block's pointers win over `entity.name`, which is the whole point of
    // "pre-bind from the type's Presentation Block".
    await waitFor(() =>
      expect(screen.getByTestId('entity-view-title')).toHaveTextContent('Augusta Ada King')
    );
    expect(screen.getByTestId('entity-view-subtitle')).toHaveTextContent('Mathematician');
    expect(screen.getByTestId('entity-view-rail-key-art')).toHaveAttribute(
      'data-key-art-state',
      'image'
    );
    expect(screen.getByTestId('entity-view-rail-key-art-image')).toHaveAttribute(
      'src',
      'https://cdn/ada.jpg'
    );
  });

  /**
   * The fallback, and it keys off exactly one thing: `presentation === null` on
   * The catalog row. With no Block AND no name there is nothing left but the type's
   * own label.
   */
  it('falls back to type-name identity for a type with NO Block and no name', async () => {
    route({
      definition: body({ sections: [] }),
      entity: { name: '', metadata: {} },
      types: entityTypes([
        { id: 'person', displayName: 'Person', icon: 'user', presentation: null },
      ]),
    });
    renderRoute();
    await awaitCatalog();

    expect(screen.getByTestId('entity-view-title')).toHaveTextContent('Person');
    // No block subtitle pointer and no authored bindings → NO subtitle element.
    expect(screen.queryByTestId('entity-view-subtitle')).not.toBeInTheDocument();
  });

  it('renders NO subtitle element when every configured binding misses', async () => {
    route({
      definition: body({ header: { subtitleBindings: ['role', 'craft'] }, sections: [] }),
      entity: { metadata: {} },
    });
    renderRoute();
    await awaitHeader();
    expect(screen.queryByTestId('entity-view-subtitle')).not.toBeInTheDocument();
  });

  it('joins a composite subtitle with " · " and drops a middle miss', async () => {
    route({
      definition: body({
        header: { subtitleBindings: ['role', 'gone', 'born'] },
        sections: [],
      }),
      entity: { metadata: { role: 'Director', born: 1984 } },
    });
    renderRoute();
    await awaitHeader();

    const subtitle = screen.getByTestId('entity-view-subtitle');
    expect(subtitle).toHaveTextContent('Director · 1984');
    expect(subtitle.textContent).not.toContain('· ·');
  });
});

// The page header row

describe('the page header row', () => {
  const WITH_ANCESTRY: Partial<ContextSummary> = {
    ancestry: [
      {
        relationshipType: 'inSeason',
        truncated: false,
        chain: [
          { entityId: 'ent-season', title: 'Season 1', entityTypeId: 'season', tombstone: false },
          {
            entityId: 'ent-series',
            title: 'Edge of Tomorrow',
            entityTypeId: 'series',
            tombstone: false,
          },
        ],
      },
    ],
  };

  it('renders back, breadcrumb, type chip and the actions cluster', async () => {
    route({ definition: RAIL_ONLY, summary: WITH_ANCESTRY });
    renderRoute();
    await awaitHeader();

    const header = screen.getByTestId('entity-view-page-header');
    for (const testId of [
      'entity-view-back',
      'entity-view-breadcrumb',
      'entity-view-type-chip',
      'entity-view-header-actions',
    ]) {
      expect(header, testId).toContainElement(screen.getByTestId(testId));
    }
  });

  it('renders crumbs root-first with the current entity last and aria-current="page"', async () => {
    route({ definition: RAIL_ONLY, summary: WITH_ANCESTRY });
    renderRoute();
    await awaitHeader();

    // Scoped to the LABEL element per crumb, not the whole `<li>`: each ancestor
    // crumb also carries a `sm` type chip, which contributes its own text.
    const items = Array.from(
      screen.getByTestId('entity-view-breadcrumb').querySelectorAll('li')
    ).map((li) => li.querySelector('[data-testid^="breadcrumb-crumb-"]')?.textContent);
    expect(items).toEqual(['Edge of Tomorrow', 'Season 1', 'Ada Lovelace']);

    const current = screen.getByTestId('breadcrumb-crumb-current');
    expect(current).toHaveAttribute('aria-current', 'page');
    expect(current.tagName).toBe('SPAN');
  });

  /**
   * The "everywhere a type is identified", in the one place it was missing.
   *
   * `useEntityIdentityResolver`, `EntityTypeChip size='sm'` and
   * `AncestryCrumb.entityTypeId` were all built for this and all had no consumer
   * Asserted as chip AND label, because a chip that
   * REPLACED the label would make the trail unreadable.
   */
  it('renders a sm type chip beside each ancestor crumb label', async () => {
    route({ definition: RAIL_ONLY, summary: WITH_ANCESTRY });
    renderRoute();
    await awaitHeader();

    const seriesChip = screen.getByTestId('breadcrumb-type-chip-ent-series-0');
    expect(seriesChip).toHaveAttribute('data-identity-slug', 'series');
    // The chip paints through its seeded SLOT, and the label is still there beside it.
    expect(seriesChip).toHaveAttribute('data-identity-slot', 'series');
    expect(seriesChip).toHaveTextContent('Series');
    expect(screen.getByTestId('breadcrumb-crumb-ent-series-0')).toHaveTextContent(
      'Edge of Tomorrow'
    );

    expect(screen.getByTestId('breadcrumb-type-chip-ent-season-1')).toHaveAttribute(
      'data-identity-slug',
      'season'
    );
  });

  /**
   * The header row already renders the page entity's chip immediately after the
   * `<nav>`; a second one on the current crumb would be the same identity twice in
   * one row. The ellipsis stands in for entities it does not name, so it has no
   * single type to identify.
   */
  it('renders no type chip on the current crumb or the ellipsis', async () => {
    route({
      definition: RAIL_ONLY,
      summary: {
        ancestry: [
          {
            relationshipType: 'inSeason',
            truncated: true,
            chain: [
              {
                entityId: 'ent-season',
                title: 'Season 1',
                entityTypeId: 'season',
                tombstone: false,
              },
            ],
          },
        ],
      },
    });
    renderRoute();
    await awaitHeader();

    expect(screen.queryByTestId('breadcrumb-type-chip-current')).not.toBeInTheDocument();
    expect(screen.queryByTestId('breadcrumb-type-chip-ellipsis')).not.toBeInTheDocument();
    // The ancestor still has one, so this row is not just asserting an empty page.
    expect(screen.getByTestId('breadcrumb-type-chip-ent-season-0')).toBeInTheDocument();
    // And the page-level chip is still exactly one element.
    expect(screen.getByTestId('entity-view-type-chip')).toBeInTheDocument();
  });

  /** A crumb goes to the target's RESOLVED view — the same route this page is. */
  it('links each parent crumb to the entity-detail route', async () => {
    route({ definition: RAIL_ONLY, summary: WITH_ANCESTRY });
    renderRoute();
    await awaitHeader();

    const link = screen.getByTestId('breadcrumb-crumb-ent-series-0');
    expect(link.tagName).toBe('A');
    expect(link).toHaveAttribute('href', '/metadata/entities/ent-series');
  });

  it('renders NO breadcrumb when the ancestry is empty (missing relation)', async () => {
    route({ definition: RAIL_ONLY, summary: { ancestry: [] } });
    renderRoute();
    await awaitHeader();
    expect(screen.queryByTestId('entity-view-breadcrumb')).not.toBeInTheDocument();
  });

  it('renders no breadcrumb when the definition turns it off explicitly', async () => {
    route({
      definition: body({ header: { breadcrumb: false }, sections: [] }),
      summary: WITH_ANCESTRY,
    });
    renderRoute();
    await awaitHeader();
    expect(screen.queryByTestId('entity-view-breadcrumb')).not.toBeInTheDocument();
  });

  it('renders a truncated chain with a leading ellipsis crumb that is not a link', async () => {
    route({
      definition: RAIL_ONLY,
      summary: {
        ancestry: [
          {
            relationshipType: 'inSeason',
            truncated: true,
            chain: [
              {
                entityId: 'ent-season',
                title: 'Season 1',
                entityTypeId: 'season',
                tombstone: false,
              },
            ],
          },
        ],
      },
    });
    renderRoute();
    await awaitHeader();

    const ellipsis = screen.getByTestId('breadcrumb-crumb-ellipsis');
    expect(ellipsis.tagName).toBe('SPAN');
    expect(ellipsis).toHaveTextContent('\u2026');
    /**
     * `aria-hidden` on the LIST ITEM, not just on the span. Hiding only the span left
     * a present, nameless `<li>` in the `<ol>` — announced as an empty list item.
     */
    const item = ellipsis.closest('li');
    expect(item).toHaveAttribute('aria-hidden', 'true');
    expect(ellipsis).not.toHaveAttribute('aria-hidden');
  });

  it('renders a tombstoned parent as text, never as a live link into a 404', async () => {
    route({
      definition: RAIL_ONLY,
      summary: {
        ancestry: [
          {
            relationshipType: 'inSeason',
            truncated: false,
            chain: [
              {
                entityId: 'ent-gone',
                title: 'Deleted Season',
                entityTypeId: 'season',
                tombstone: true,
              },
            ],
          },
        ],
      },
    });
    renderRoute();
    await awaitHeader();

    const crumb = screen.getByTestId('breadcrumb-crumb-ent-gone-0');
    expect(crumb.tagName).toBe('SPAN');
    expect(crumb).toHaveAttribute('data-tombstone', 'true');
    // The marking a screen reader can actually perceive. A class and a
    // `data-` attribute reach nothing, so this is the assertion that fails
    // if the tombstone marking is deleted.
    expect(crumb).toHaveTextContent('VIEW_RENDERER.GRAPH_TOMBSTONE_ANNOUNCEMENT');
    expect(crumb).toHaveTextContent('Deleted Season');
    // It renders — the edge is truth — it just is not a link.
    expect(screen.getByTestId('entity-view-breadcrumb').querySelector('a')).toBeNull();
  });

  it('substitutes the untitled fallback for a null-titled parent', async () => {
    route({
      definition: RAIL_ONLY,
      summary: {
        ancestry: [
          {
            relationshipType: 'inSeason',
            truncated: false,
            chain: [{ entityId: 'ent-x', title: null, entityTypeId: 'season', tombstone: false }],
          },
        ],
      },
    });
    renderRoute();
    await awaitHeader();

    // Substring, not equality: the mocked `t` returns the raw key, which is longer
    // than the crumb cap and therefore arrives truncated. What matters is that the
    // crumb is not BLANK and that it is the untitled fallback.
    const crumb = screen.getByTestId('breadcrumb-crumb-ent-x-0');
    expect(crumb.textContent?.trim()).not.toBe('');
    expect(crumb.textContent).toContain('UNTITLED');
  });

  it('renders the longest chain when an entity sits in several hierarchies', async () => {
    route({
      definition: RAIL_ONLY,
      summary: {
        ancestry: [
          {
            relationshipType: 'partOf',
            truncated: false,
            chain: [{ entityId: 'ent-a', title: 'Shallow', entityTypeId: 'x', tombstone: false }],
          },
          {
            relationshipType: 'inSeason',
            truncated: false,
            chain: [
              { entityId: 'ent-b', title: 'Season 1', entityTypeId: 'season', tombstone: false },
              {
                entityId: 'ent-c',
                title: 'Edge of Tomorrow',
                entityTypeId: 'series',
                tombstone: false,
              },
            ],
          },
        ],
      },
    });
    renderRoute();
    await awaitHeader();

    const text = screen.getByTestId('entity-view-breadcrumb').textContent ?? '';
    expect(text).toContain('Edge of Tomorrow');
    expect(text).toContain('Season 1');
    expect(text).not.toContain('Shallow');
  });
});

// The actions cluster

describe('the actions cluster', () => {
  it('renders the ⋯ overflow even with zero bound actions (a STANDING element)', async () => {
    route({ definition: RAIL_ONLY });
    renderRoute();
    await awaitHeader();

    expect(screen.getByTestId('header-action-overflow')).toBeInTheDocument();
    expect(screen.queryByTestId('header-action-run-workflow')).not.toBeInTheDocument();
    expect(screen.queryByTestId('header-action-graph')).not.toBeInTheDocument();
  });

  it('carries the three platform utilities, which is why it is never empty', async () => {
    route({ definition: RAIL_ONLY });
    renderRoute();
    await awaitHeader();

    await userEvent.click(screen.getByTestId('header-action-overflow'));
    for (const utility of ['COPY_LINK', 'REFRESH_DATA', 'REPORT_ISSUE']) {
      expect(await screen.findByTestId(`header-utility-${utility}`)).toBeInTheDocument();
    }
  });

  it('offers a card-details toggle whose label flips when activated', async () => {
    route({ definition: RAIL_ONLY });
    renderRoute();
    await awaitHeader();

    await userEvent.click(screen.getByTestId('header-action-overflow'));
    const toggle = await screen.findByTestId('header-utility-toggle-card-details');
    // This test harness renders i18n KEYS (the entities namespace is not bundled with
    // these two new keys here), so assert on the key, which is what flips. Both are the
    // only possibilities; capture whichever is current so the test does not depend on the
    // shared persisted store's starting value.
    const HIDE = 'VIEW_RENDERER.TOGGLE_CARD_DETAILS_HIDE';
    const SHOW = 'VIEW_RENDERER.TOGGLE_CARD_DETAILS_SHOW';
    const before = toggle.textContent ?? '';
    expect([HIDE, SHOW]).toContain(before);

    await userEvent.click(toggle);
    // Re-open the menu (a select closes it) and the label must now be the OTHER one.
    await userEvent.click(screen.getByTestId('header-action-overflow'));
    const after = (await screen.findByTestId('header-utility-toggle-card-details')).textContent;
    expect(after).not.toBe(before);
    expect([HIDE, SHOW]).toContain(after ?? '');

    // Restore the prior value so sibling tests see the state they started with.
    await userEvent.click(screen.getByTestId('header-utility-toggle-card-details'));
  });

  /**
   * REWROTE this row's input, not its claim.
   *
   * It used to feed `body.actions` + `summary.actions.runWorkflow: true`. That combination
   * draws a menu item for a workflow that has since been deleted, because the boolean only
   * says "this tenant has *some* live workflow" — the exact broken affordance that must never ship.
   * The menu now reads `summary.actionSlots`, the server's per-slot effective set, and the
   * definition is not consulted for it at all. The boolean itself is gone from the wire.
   *
   * `body.actions` is deliberately left EMPTY here: if the component still read it, this row
   * would go red, so the input is itself the proof that the rewire happened.
   */
  it('renders ONE Run workflow menu collecting every OFFERED slot', async () => {
    route({
      definition: body({ sections: [], actions: [] }),
      summary: {
        actionSlots: [
          actionSlot({ slotId: 'header:0', workflowId: 'wf-a', label: 'Rebuild proxies' }),
          actionSlot({ slotId: 'header:1', workflowId: 'wf-b', label: 'Re-run OCR' }),
        ],
      },
    });
    renderRoute();
    await awaitHeader();

    // ONE trigger, not two buttons.
    expect(screen.getAllByTestId('header-action-run-workflow')).toHaveLength(1);
    await userEvent.click(screen.getByTestId('header-action-run-workflow'));
    expect(await screen.findByTestId('header-action-run-workflow-item-header:0')).toHaveTextContent(
      'Rebuild proxies'
    );
    expect(screen.getByTestId('header-action-run-workflow-item-header:1')).toHaveTextContent(
      'Re-run OCR'
    );
  });

  /**
   * The load-bearing negative: a definition that BINDS a header trigger and a server that
   * offered NO slot for it must render no menu. This is the withheld case — a caller without
   * `pipelines:execute`, an author's reserved visibility rule, or a deleted workflow all
   * arrive here as an empty set, and the reader must not be able to tell which.
   *
   * It replaces three former rows (`bound but NOT permitted`, `action key ABSENT`, `permitted
   * but nothing bound`) that all distinguished cases the client can no longer see: there is
   * one input now, so there is one row.
   */
  it('renders NO menu for a bound trigger the server did not offer', async () => {
    route({
      definition: body({
        sections: [],
        actions: [{ placement: 'header', actionType: 'workflow-trigger', workflowId: 'wf-a' }],
      }),
      summary: { actionSlots: [] },
    });
    renderRoute();
    await awaitHeader();
    expect(screen.queryByTestId('header-action-run-workflow')).not.toBeInTheDocument();
  });

  /**
   * Fail-closed for a pre-5.3 deployment: an ABSENT `actionSlots` is not an offer.
   *
   * `actions` is fed the four keys a current server sends, deliberately: the menu must be
   * decided by `actionSlots` and nothing in `actions`, and a row that passed no `actions`
   * at all could not tell the difference between "read the wrong key" and "read nothing".
   */
  it('renders NO menu when actionSlots is absent entirely', async () => {
    route({
      definition: body({
        sections: [],
        actions: [{ placement: 'header', actionType: 'workflow-trigger', workflowId: 'wf-a' }],
      }),
      summary: { actions: { ...SERVER_ACTIONS_NONE } },
    });
    renderRoute();
    await awaitHeader();
    expect(screen.queryByTestId('header-action-run-workflow')).not.toBeInTheDocument();
  });

  /**
   * A LEGACY `runWorkflow` on the wire is not an input, in either direction.
   *
   * This row used to pin that the boolean was neither sufficient (a client reading it as
   * the offer would draw a menu with nothing in it) nor required (a client ANDing it would
   * hide every action in a tenant whose event-fed projection had not heard of a workflow
   * yet). The server no longer sends it — the action-slots change deleted its only readers and the key
   * has now been removed — so what is worth pinning is that a client meeting one anyway,
   * from an older deployment, still decides on `actionSlots` alone. `false` beside an
   * OFFERED slot is the harder direction: the menu must still render.
   */
  it('ignores a legacy runWorkflow on the wire and decides on actionSlots alone', async () => {
    route({
      definition: body({ sections: [], actions: [] }),
      summary: {
        actions: { ...SERVER_ACTIONS_NONE, runWorkflow: false },
        actionSlots: [actionSlot({ label: 'Rebuild' })],
      },
    });
    renderRoute();
    await awaitHeader();
    expect(await screen.findByTestId('header-action-run-workflow')).toBeInTheDocument();
  });

  /**
   * The launch. The logged-intent seam was turned into a real call, so this row
   * inverts: activating an item must reach the pipelines execution API with the
   * per-placement payload, and must NOT log an intent instead.
   *
   * The payload assertions live here rather than only in `workflowLaunch.test.ts` because
   * this is the only layer that can prove the RIGHT slot and the RIGHT placement context
   * reach the builder — the pure test can prove the shape but not the wiring.
   */
  it('launches through the pipelines execution API with the header payload', async () => {
    route({
      definition: body({ sections: [], actions: [] }),
      summary: {
        actionSlots: [actionSlot({ workflowId: 'wf-a', label: 'Rebuild' })],
      },
    });
    mockPost.mockResolvedValue(envelope({ execution_id: 'manual-42', queued: true }));
    renderRoute();
    await awaitHeader();

    await userEvent.click(screen.getByTestId('header-action-run-workflow'));
    await userEvent.click(await screen.findByTestId('header-action-run-workflow-item-header:0'));

    expect(mockPost).toHaveBeenCalledWith('pipelines/wf-a/executions', {
      input: {
        source: 'entity-view',
        slotId: 'header:0',
        placement: 'header',
        entity: { entityId: ENTITY_ID, entityTypeId: 'person' },
        view: { scope: 'tenant', version: 3 },
      },
    });
    // Rule: header = entity. No section, no target, no asset ids.
    const [, payload] = mockPost.mock.calls[0] as [string, { input: Record<string, unknown> }];
    expect(Object.keys(payload.input).sort()).toEqual([
      'entity',
      'placement',
      'slotId',
      'source',
      'view',
    ]);
  });

  /** The confirmation, and the deep link to the run. */
  it('confirms the launch and deep-links the execution', async () => {
    route({
      definition: body({ sections: [], actions: [] }),
      summary: { actionSlots: [actionSlot({ workflowId: 'wf-a', label: 'Rebuild' })] },
    });
    mockPost.mockResolvedValue(envelope({ execution_id: 'manual-42', queued: true }));
    renderRoute();
    await awaitHeader();

    await userEvent.click(screen.getByTestId('header-action-run-workflow'));
    await userEvent.click(await screen.findByTestId('header-action-run-workflow-item-header:0'));

    expect(await screen.findByTestId('workflow-launch-confirmed')).toBeInTheDocument();
    // A REAL anchor, so middle-click and copy-link work — a reader who just started a long
    // run wants it in a second tab, not instead of the page they launched it from.
    const link = screen.getByTestId('workflow-launch-link');
    expect(link).toHaveAttribute('href', expect.stringContaining('executionId=manual-42'));
  });

  /**
   * A refusal gets its OWN sentence, not a generic failure.
   *
   * `pipelines:execute` is coarser than the per-pipeline `trigger` grant the offer cannot
   * see, so this refusal is the one most likely to be hit by somebody who did nothing wrong
   * — and "ask an administrator" is a different next step from "try again".
   */
  it('names a 403 as a permission refusal rather than a failure', async () => {
    route({
      definition: body({ sections: [], actions: [] }),
      summary: { actionSlots: [actionSlot({ workflowId: 'wf-a', label: 'Rebuild' })] },
    });
    mockPost.mockRejectedValue(apiError(403));
    renderRoute();
    await awaitHeader();

    await userEvent.click(screen.getByTestId('header-action-run-workflow'));
    await userEvent.click(await screen.findByTestId('header-action-run-workflow-item-header:0'));

    expect(await screen.findByTestId('workflow-launch-refused-FORBIDDEN')).toBeInTheDocument();
    expect(screen.queryByTestId('workflow-launch-refused-FAILED')).not.toBeInTheDocument();
  });

  /** No offered slot, no live region at all — the AC's "empty slots render nothing". */
  it('mounts no launch status region on a page with no offered slot', async () => {
    route({ definition: RAIL_ONLY, summary: { actionSlots: [] } });
    renderRoute();
    await awaitHeader();
    expect(screen.queryByTestId('workflow-launch-status')).not.toBeInTheDocument();
  });

  /**
   * The region must EXIST before it ever carries text: a live region that mounts together
   * with its message is not announced by most screen readers (the trap a review
   * found on the re-adopt surface). It holds by construction because the menu and the region
   * read the same `actionSlots`, and this row is what keeps that true.
   */
  it('mounts the launch status region EMPTY, before any launch', async () => {
    route({
      definition: body({ sections: [], actions: [] }),
      summary: { actionSlots: [actionSlot({ label: 'Rebuild' })] },
    });
    renderRoute();
    await awaitHeader();

    const region = await screen.findByTestId('workflow-launch-status');
    expect(region).toBeInTheDocument();
    expect(region).toHaveTextContent('');
  });

  /**
   * **REPLACES `renders the graph launcher when both graph flags are on`**.
   *
   * That row asserted the button PRESENT on the config flags alone, and it was green for
   * the length of the epic while the button opened nothing: `EntityViewRoute` passes no
   * `onExploreGraph`, so a press fell through to a logged intent. A later change built the
   * flag that answers this (`ViewSurface.graphLaunch.available`) and used it to hide its
   * OWN launcher button, which left the two launch points disagreeing about whether a
   * graph exists.
   *
   * So the claim inverts: placement alone must NOT produce a button. The negative flag
   * pairs stay in `headerAffordances.test.ts`, which is the config predicate's own suite.
   */
  /**
   * The Graph Modal is now mounted, so `EntityViewRoute` now publishes
   * `available: true` and this row asserts the OPPOSITE of what it asserted through
   * The button is present on the real page.
   *
   * The gate itself has not gone away and must not: the `available: false` direction
   * is pinned immediately below, under a test provider, because the route can no
   * longer produce that state.
   */
  it('renders the graph button now that the route mounts a graph surface', async () => {
    route({
      definition: body({
        sections: [],
        graph: { enabled: true, launchPoints: { headerAction: true } },
      }),
    });
    renderRoute();
    await awaitHeader();

    expect(screen.getByTestId('header-action-graph')).toBeInTheDocument();
    expect(screen.getByTestId('header-action-overflow')).toBeInTheDocument();
  });

  it('still hides the graph button when no surface is available', async () => {
    render(
      <ViewSurfaceProvider
        openVersionHistory={() => {}}
        openAssetPicker={() => {}}
        openLinkRelationship={() => {}}
        launchWorkflow={() => {}}
        openGraph={() => {}}
        graphLaunch={{ launcherSection: false, available: false }}
      >
        <HeaderActions entityId={ENTITY_ID} body={body({ sections: [] })} summary={undefined} />
      </ViewSurfaceProvider>
    );

    // A press that opens nothing is the one outcome this epic has refused
    // throughout; the gate survives the flip.
    expect(screen.queryByTestId('header-action-graph')).not.toBeInTheDocument();
  });

  /**
   * The other direction, which is what makes the row above a gate rather than a deletion.
   *
   * Rendered under a test `ViewSurfaceProvider` rather than through the route so the
   * press target is `openGraph` itself — the route's own modal would swallow it. Story
   * 2.2 made `available` true on the real page; this row is what proves the button is
   * wired to the surface rather than merely present.
   */
  it('renders the graph button and routes it to the page surface once one exists', async () => {
    const openGraph = vi.fn();
    render(
      <ViewSurfaceProvider
        openVersionHistory={() => {}}
        openAssetPicker={() => {}}
        openLinkRelationship={() => {}}
        launchWorkflow={() => {}}
        openGraph={openGraph}
        graphLaunch={{ launcherSection: false, available: true }}
      >
        <HeaderActions
          entityId={ENTITY_ID}
          body={body({
            sections: [],
            graph: { enabled: true, launchPoints: { headerAction: true } },
          })}
        />
      </ViewSurfaceProvider>
    );

    await userEvent.click(screen.getByTestId('header-action-graph'));
    expect(openGraph).toHaveBeenCalledTimes(1);
    // Not a logged intent any more: the button opens the surface it was gated on.
    expect(
      mockLogger.info.mock.calls.some(([message]) =>
        String(message).includes('graph launcher activated')
      )
    ).toBe(false);
  });

  /** A caller with its own handler is also a surface, and keeps the button. */
  it('keeps the button for a caller that passes its own handler', async () => {
    const onExploreGraph = vi.fn();
    render(
      <HeaderActions
        entityId={ENTITY_ID}
        body={body({
          sections: [],
          graph: { enabled: true, launchPoints: { headerAction: true } },
        })}
        onExploreGraph={onExploreGraph}
      />
    );

    await userEvent.click(screen.getByTestId('header-action-graph'));
    expect(onExploreGraph).toHaveBeenCalledTimes(1);
  });
});

// The identity rail

describe('the identity rail', () => {
  it('renders the identity content ABOVE the rail sections', async () => {
    route({
      definition: body({
        sections: [
          {
            id: 'rail-meta',
            component: 'metadata-table',
            label: 'Details',
            placement: { rail: true },
          },
        ],
      }),
    });
    renderRoute();
    await awaitHeader();

    const identity = screen.getByTestId('entity-view-rail-identity');
    const section = screen.getByTestId('view-section-rail-meta');
    expect(
      identity.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  });

  it('renders the rail column even with no rail-placed section', async () => {
    route({ definition: RAIL_ONLY });
    renderRoute();
    await awaitHeader();
    expect(screen.getByTestId('entity-view-identity-rail')).toBeInTheDocument();
    expect(screen.getByTestId('entity-view-rail-identity')).toBeInTheDocument();
  });

  it('renders the key art at the authored aspect, defaulting to 16/10', async () => {
    route({ definition: RAIL_ONLY });
    renderRoute();
    await awaitHeader();
    expect(screen.getByTestId('entity-view-rail-key-art')).toHaveClass('aspect-[16/10]');
  });

  /**
   * The Person reference rail is 4:5, and it is authored — not a per-type rule. The
   * `header.aspect` preset is the channel; a renderer that hardcoded `slug ===
   * 'person'` would pass a looser test and be wrong for a tenant type.
   */
  it('renders the 4:5 portrait when the definition authors it', async () => {
    route({ definition: body({ header: { aspect: '4:5' }, sections: [] }) });
    renderRoute();
    await awaitHeader();

    const keyArt = screen.getByTestId('entity-view-rail-key-art');
    expect(keyArt).toHaveClass('aspect-[4/5]');
    expect(keyArt).not.toHaveClass('aspect-[16/10]');
  });

  it('renders the badge row as BOTH resolved bindings and hardcoded state chips', async () => {
    route({
      definition: body({ header: { badgeBindings: ['rights'] }, sections: [] }),
      entity: {
        metadata: { rights: 'Rights on file' },
        status: 'deprecated',
        origin: 'workflow',
        confidence: 0.82,
      },
    });
    renderRoute();
    await awaitHeader();

    // Bound half.
    expect(screen.getByTestId('header-badge-rights')).toHaveTextContent('Rights on file');
    expect(screen.getByTestId('header-badge-rights')).toHaveAttribute('data-badge-kind', 'bound');
    // State half — no binding channel exists for these, which is why they are here.
    for (const testId of [
      'header-badge-status',
      'header-badge-origin',
      'header-badge-confidence',
    ]) {
      expect(screen.getByTestId(testId), testId).toHaveAttribute('data-badge-kind', 'state');
    }
    expect(screen.getByTestId('header-badge-confidence')).toHaveTextContent('82');
  });

  it('renders no status chip for an active entity and no badge row when nothing applies', async () => {
    route({ definition: RAIL_ONLY, entity: { status: 'active' } });
    renderRoute();
    await awaitHeader();
    expect(screen.queryByTestId('header-badge-status')).not.toBeInTheDocument();
    expect(screen.queryByTestId('entity-view-rail-badges')).not.toBeInTheDocument();
  });
});

// Monogram + the change chip

describe('monogram fallbacks and the change-key-art chip', () => {
  it('renders the monogram when no thumbnail resolves — never a broken image', async () => {
    route({ definition: RAIL_ONLY, entity: { name: 'Maya Chen' } });
    renderRoute();
    await awaitHeader();

    const keyArt = screen.getByTestId('entity-view-rail-key-art');
    expect(keyArt).toHaveAttribute('data-key-art-state', 'monogram');
    expect(screen.getByTestId('entity-view-rail-key-art-monogram')).toHaveTextContent('MC');
    expect(screen.queryByTestId('entity-view-rail-key-art-image')).not.toBeInTheDocument();
  });

  it('falls back to the monogram when the image 404s at load time', async () => {
    route({
      definition: body({ header: { thumbnailBinding: 'headshot' }, sections: [] }),
      entity: { name: 'Maya Chen', metadata: { headshot: 'https://cdn/gone.jpg' } },
    });
    renderRoute();
    await awaitHeader();

    const image = await screen.findByTestId('entity-view-rail-key-art-image');
    // jsdom never loads images, so the failure is dispatched rather than awaited —
    // which is exactly the event a real 404 fires.
    image.dispatchEvent(new Event('error'));

    await waitFor(() =>
      expect(screen.getByTestId('entity-view-rail-key-art')).toHaveAttribute(
        'data-key-art-state',
        'monogram'
      )
    );
    expect(screen.getByTestId('entity-view-rail-key-art-monogram')).toHaveTextContent('MC');
  });

  it('renders the change chip only when the author toggle AND the capability agree', async () => {
    route({
      definition: body({ header: { keyArt: true }, sections: [] }),
      summary: { actions: { update: true } },
    });
    renderRoute();
    await awaitHeader();
    expect(screen.getByTestId('entity-view-rail-key-art-change')).toBeInTheDocument();
  });

  /**
   * `actions: {}` is stated EXPLICITLY here, and it is the one shape that means
   * "not evaluated" — distinct from the live server's all-`false`, which
   * `summaryDoc()` now defaults to. Both must hide the chip, and this row is the
   * absent-key half.
   */
  it('hides the change chip with the toggle on but the capability absent (fail-closed)', async () => {
    route({
      definition: body({ header: { keyArt: true }, sections: [] }),
      summary: { actions: {} },
    });
    renderRoute();
    await awaitHeader();
    expect(screen.queryByTestId('entity-view-rail-key-art-change')).not.toBeInTheDocument();
  });

  /** The other half: the LIVE server's four-key all-`false`, which is the fixture default. */
  it('hides the change chip with the toggle on but the server denying update', async () => {
    route({
      definition: body({ header: { keyArt: true }, sections: [] }),
      summary: { actions: { ...SERVER_ACTIONS_NONE } },
    });
    renderRoute();
    await awaitHeader();
    expect(screen.queryByTestId('entity-view-rail-key-art-change')).not.toBeInTheDocument();
  });

  it('hides the change chip with the capability but the toggle off', async () => {
    route({ definition: RAIL_ONLY, summary: { actions: { update: true } } });
    renderRoute();
    await awaitHeader();
    expect(screen.queryByTestId('entity-view-rail-key-art-change')).not.toBeInTheDocument();
  });

  /**
   * The real picker replaced the logging seam, and added the third
   * chip state: the type's Presentation Block names no `thumbnailField`, so there
   * is nowhere to write a key art to and no backend `thumbnail` field to invent
   * one. The chip is therefore DISABLED with a reason — not hidden (that is for a
   * wholly-lacked capability) and not a picker whose selection is discarded.
   *
   * `entityTypes()` defaults `presentation` to `null`, which is exactly this case.
   */
  it('disables the change chip and names the reason when the type configures no key-art field', async () => {
    route({
      definition: body({ header: { keyArt: true }, sections: [] }),
      summary: { actions: { update: true } },
      capabilities: { '*': { write: true } },
    });
    renderRoute();
    await awaitHeader();

    const chip = screen.getByTestId('entity-view-rail-key-art-change');
    expect(chip).toBeDisabled();
    expect(chip.getAttribute('aria-label')).toContain('VIEW_RENDERER.KEY_ART_NO_FIELD');
    // No picker, and no pretend-open either.
    await userEvent.click(chip);
    expect(screen.queryByTestId('entity-view-asset-picker')).not.toBeInTheDocument();
  });

  /**
   * The second eligibility gate, and the one a review found missing: a type with an UNGOVERNED schema (`sourceSchemaId: null`, the
   * `entityTypes()` default) has a field name but no namespace to write it into.
   * `PATCH /entities/{id}/metadata` addresses namespaces at the top level, so
   * without one there is no addressable write — the same disabled-with-reason state
   * as no field at all, rather than a picker aimed at an invented key.
   */
  it('disables the change chip when the type has a key-art field but no schema to write it into', async () => {
    route({
      definition: body({
        header: { keyArt: true, thumbnailBinding: 'posterImage' },
        sections: [],
      }),
      summary: { actions: { update: true } },
      capabilities: { '*': { write: true } },
    });
    renderRoute();
    await awaitHeader();
    await awaitCatalog();

    const chip = screen.getByTestId('entity-view-rail-key-art-change');
    expect(chip).toBeDisabled();
    expect(chip.getAttribute('aria-label')).toContain('VIEW_RENDERER.KEY_ART_NO_FIELD');
  });

  /**
   * The gate the WRITE is actually enforced by.
   *
   * The first cut enabled this chip on the core-plane `actions.update` while the
   * write is grant-checked as `metadata_grants: write` on a namespace — so on any
   * tenant without a wildcard grant the chip was enabled precisely for the callers
   * who would always 403. Both halves are asserted here from ONE definition and ONE
   * governed type, so the only thing that differs between the two renders is the
   * grant: `update: true` is granted in both, and it is not enough.
   */
  it('disables the change chip when the caller holds no write grant on the type schema', async () => {
    const GOVERNED = {
      definition: body({
        header: { keyArt: true, thumbnailBinding: 'posterImage' },
        sections: [],
      }),
      summary: { actions: { update: true } },
      types: entityTypes([
        {
          id: 'person',
          displayName: 'Person',
          pluralDisplayName: 'People',
          sourceSchemaId: 'sch-person',
        },
      ]),
    };

    route({ ...GOVERNED, capabilities: {} });
    const denied = renderRoute();
    await awaitHeader();
    await awaitCatalog();
    await waitFor(() =>
      expect(screen.getByTestId('entity-view-rail-key-art-change')).toBeDisabled()
    );
    // Named, not merely disabled — and it names the exact grant, the same string
    // shape the metadata card's grant-less row uses.
    expect(
      screen.getByTestId('entity-view-rail-key-art-change').getAttribute('aria-label')
    ).toContain('metadata_grants: write · sch-person');
    denied.unmount();

    // The ONLY change: the write grant on that namespace.
    route({ ...GOVERNED, capabilities: { 'sch-person': { write: true } } });
    renderRoute();
    await awaitHeader();
    await awaitCatalog();
    await waitFor(() =>
      expect(screen.getByTestId('entity-view-rail-key-art-change')).not.toBeDisabled()
    );
  });

  /**
   * The configured case: `header.thumbnailBinding` names the field, the type's
   * `sourceSchemaId` names the namespace, and the caller holds the write grant on
   * it — so the chip is enabled and opens the platform asset-picker SIDE PANEL
   * against that `{namespace, field}` target.
   *
   * The panel's subtitle carries the FULLY QUALIFIED target, which is the assertion
   * that matters: a subtitle naming only the field would hide the namespace the
   * write is addressed by, and a picker that opened without a namespace would be
   * the flat-body bug the review disproved.
   */
  it('opens the asset-picker panel against the namespace-qualified key-art target', async () => {
    route({
      definition: body({
        header: { keyArt: true, thumbnailBinding: 'posterImage' },
        sections: [],
      }),
      summary: { actions: { update: true } },
      types: entityTypes([
        {
          id: 'person',
          displayName: 'Person',
          pluralDisplayName: 'People',
          sourceSchemaId: 'sch-person',
        },
      ]),
      capabilities: { 'sch-person': { write: true } },
    });
    renderRoute();
    await awaitHeader();
    await awaitCatalog();

    const chip = screen.getByTestId('entity-view-rail-key-art-change');
    await waitFor(() => expect(chip).not.toBeDisabled());
    await userEvent.click(chip);
    expect(await screen.findByTestId('entity-view-asset-picker')).toBeInTheDocument();
    expect(screen.getByText('sch-person.posterImage')).toBeInTheDocument();
  });

  /**
   * A page with no key-art affordance must not pay for the capabilities document.
   *
   * The grant gate is a new read on this surface, and the fan-out test pins the page-open read
   * set exactly — so it is `enabled`-gated on the chip being eligible at all. With
   * `header.keyArt` off there is no chip, and therefore no request.
   */
  it('issues no capabilities read on a page whose header offers no key-art chip', async () => {
    route({ definition: RAIL_ONLY, summary: { actions: { update: true } } });
    renderRoute();
    await awaitHeader();
    await awaitCatalog();
    expect(
      mockGet.mock.calls.filter(([url]) => String(url).startsWith('schemas/capabilities'))
    ).toHaveLength(0);
  });
});

// The stacked header

describe('the stacked header', () => {
  // Coordinates live in the type's namespace as a compiled geoPoint — the ONLY shape
  // the header reads since the latitude/longitude string convention was removed.
  // Address and timezone stay conventional.
  const LOCATION_NS = 'sch-system-entity-location';
  const LOCATION_ENTITY = {
    entityTypeId: 'location',
    name: 'Los Angeles Studio A',
    metadata: {
      description: 'Primary sound stage on the historic studio lot.',
      address: '555 Studio Way, Los Angeles, CA 90028',
      timezone: 'PT (UTC−8)',
      [LOCATION_NS]: { coordinates: { lat: 34.1025, lon: -118.3263 } },
    },
  };
  /** The map section that binds the geoPoint, plus the classification that makes it geo. */
  const GEO_MAP_SECTION = {
    id: 'where',
    component: 'map',
    label: 'Where',
    bindings: { fields: ['coordinates'] },
  } as const;
  const LOCATION_GEO_TYPES = { location: { keys: { coordinates: { type: 'geoPoint' } } } };

  function stacked(sections: ViewDefinitionBody['sections']) {
    return body({ arrangement: 'stacked', sections });
  }

  it('renders photo, title, badges, description and the address line', async () => {
    route({
      definition: stacked([{ id: 'body-1', component: 'timeline' }, GEO_MAP_SECTION]),
      entity: { ...LOCATION_ENTITY, status: 'inactive' },
      resolvableTypes: LOCATION_GEO_TYPES,
    });
    renderRoute();
    await awaitHeader();

    expect(screen.getByTestId('entity-view-stacked-photo')).toBeInTheDocument();
    expect(screen.getByTestId('entity-view-title')).toHaveTextContent('Los Angeles Studio A');
    expect(screen.getByTestId('header-badge-status')).toBeInTheDocument();
    expect(screen.getByTestId('entity-view-stacked-description')).toHaveTextContent(
      'Primary sound stage on the historic studio lot.'
    );
    const address = screen.getByTestId('entity-view-stacked-address');
    expect(address).toHaveTextContent('555 Studio Way, Los Angeles, CA 90028');
    // The ONE formatter (`formatCoordinates`): the header line, the card line and
    // Copy GPS agree by construction.
    expect(screen.getByTestId('entity-view-stacked-coordinates')).toHaveTextContent(
      '34.1025, -118.3263'
    );
    expect(screen.getByTestId('entity-view-stacked-timezone')).toHaveTextContent('PT (UTC−8)');
  });

  it('shows the place parts a lookup stored, and only those present', async () => {
    route({
      definition: stacked([GEO_MAP_SECTION]),
      entity: {
        ...LOCATION_ENTITY,
        metadata: {
          [LOCATION_NS]: {
            coordinates: { lat: 38.97678, lon: -76.49015 },
            address: 'MD, United States',
            region: 'Maryland',
            countryCode: 'US',
          },
        },
      },
      resolvableTypes: LOCATION_GEO_TYPES,
    });
    renderRoute();
    await awaitHeader();

    const parts = screen.getByTestId('entity-view-stacked-place-parts');
    expect(screen.getByTestId('entity-view-stacked-place-region')).toHaveTextContent(
      'VIEW_RENDERER.PLACE_REGIONMaryland'
    );
    expect(screen.getByTestId('entity-view-stacked-place-countryCode')).toHaveTextContent('US');
    expect(screen.queryByTestId('entity-view-stacked-place-locality')).toBeNull();
    expect(screen.queryByTestId('entity-view-stacked-place-postalCode')).toBeNull();
    expect(parts.tagName).toBe('DL');
  });

  it('draws no place-parts line when none is stored', async () => {
    route({
      definition: stacked([GEO_MAP_SECTION]),
      entity: LOCATION_ENTITY,
      resolvableTypes: LOCATION_GEO_TYPES,
    });
    renderRoute();
    await awaitHeader();
    expect(screen.queryByTestId('entity-view-stacked-place-parts')).toBeNull();
  });

  /**
   * The `header` contract has no `descriptionBinding`, so the stacked description block
   * is convention-driven and drawn for EVERY stacked view. The shipped
   * `location-entity-view` seed also binds `description` as its subtitle, so the same
   * sentence rendered twice, stacked — observed on a dev environment.
   *
   * The authored channel wins and the convention block yields, so the fix holds for
   * tenant-authored views too rather than being patched one seed at a time.
   */
  /**
   * `header.mediaSize` (contract default `compact`). `feature` is the Interview page's
   * shape: the primary video claims roughly half the header on the left, the title block
   * sits beside it top-aligned. Read by the stacked header ONLY.
   */
  it('renders the identity media at the compact 190px width by default', async () => {
    route({
      definition: stacked([{ id: 'body-1', component: 'timeline' }]),
      entity: LOCATION_ENTITY,
    });
    renderRoute();
    await awaitHeader();

    expect(screen.getByTestId('entity-view-stacked-header')).toHaveAttribute(
      'data-media-size',
      'compact'
    );
    expect(screen.getByTestId('entity-view-stacked-photo').className).toContain(
      '@min-[1024px]:w-[190px]'
    );
  });

  it('header.mediaSize: feature gives the media half the header, top-aligned to the title', async () => {
    route({
      definition: body({
        arrangement: 'stacked',
        header: { mediaSize: 'feature', aspect: '16:9' },
        sections: [{ id: 'body-1', component: 'timeline' }],
      }),
      entity: { entityTypeId: 'interview', name: 'Budget interview', metadata: {} },
    });
    renderRoute();
    await awaitHeader();

    const header = screen.getByTestId('entity-view-stacked-header');
    expect(header).toHaveAttribute('data-media-size', 'feature');
    expect(header.className).toContain('@min-[1024px]:items-start');
    const photo = screen.getByTestId('entity-view-stacked-photo');
    expect(photo.className).toContain('@min-[1024px]:w-1/2');
    expect(photo.className).not.toContain('w-[190px]');
    // It keeps growing on a bigger display, in CAPPED steps: a single cap made the player
    // stop growing while the page kept widening, which reads as a small video on a big
    // monitor. Every step is still an upper bound, so it never becomes a cinema screen.
    expect(photo.className).toContain('@min-[1024px]:max-w-[720px]');
    expect(photo.className).toContain('@min-[1440px]:max-w-[880px]');
    expect(photo.className).toContain('@min-[1800px]:max-w-[1040px]');
    // The authored aspect drives the frame, so the video stays proportional.
    expect(photo.className).toContain('aspect-[16/9]');
  });

  describe('the feature-size header player', () => {
    const FEATURE = body({
      arrangement: 'stacked',
      header: { mediaSize: 'feature', aspect: '16:9' },
      sections: [{ id: 'body-1', component: 'timeline' }],
    });
    const playable = (thumbnailAssetType: string) => ({
      entityTypeId: 'interview',
      name: 'Budget interview',
      metadata: {},
      thumbnail: '/media/thumb/t/a-9/320.webp',
      thumbnailAssetType,
      primaryAssetId: 'a-9',
      primaryAssetEdge: {
        relationshipId: 'r-1',
        relationshipType: 'contains-interview',
        startTime: 30,
        endTime: 95,
      },
    });
    beforeEach(() => {
      featurePlayerProps.calls.length = 0;
    });

    it.each(['video', 'audio'])(
      'gives a %s primary asset its own player, framed by the key art, with the span',
      async (kind) => {
        route({ definition: FEATURE, entity: playable(kind) });
        renderRoute();
        await awaitHeader();
        expect(await screen.findByTestId('feature-media-player-stub')).toBeInTheDocument();
        const props = featurePlayerProps.calls[featurePlayerProps.calls.length - 1] as {
          art: Record<string, unknown>;
          className: string;
        };
        expect(props.art).toMatchObject({
          kind,
          assetId: 'a-9',
          cueSeconds: 30,
          cueEndSeconds: 95,
        });
        // The wrapper takes the feature widths; the key art frame fills it and still frames
        // the player, so the change chip and the tint stay.
        expect(props.className).toContain('@min-[1024px]:w-1/2');
        const photo = screen.getByTestId('entity-view-stacked-photo');
        expect(photo).toHaveAttribute('data-key-art-state', 'player');
        expect(within(photo).getByTestId('feature-player-surface')).toBeInTheDocument();
        expect(photo.className).not.toContain('@min-[1024px]:w-1/2');
      }
    );

    it('keeps the pooled card preview on a compact header', async () => {
      route({
        definition: stacked([{ id: 'body-1', component: 'timeline' }]),
        entity: playable('video'),
      });
      renderRoute();
      await awaitHeader();
      expect(screen.queryByTestId('feature-media-player-stub')).toBeNull();
      expect(screen.getByTestId('entity-view-stacked-photo')).toHaveAttribute(
        'data-key-art-state',
        'media'
      );
    });

    it('keeps the key art for a feature header whose art is an image', async () => {
      route({ definition: FEATURE, entity: { ...playable('image') } });
      renderRoute();
      await awaitHeader();
      expect(screen.queryByTestId('feature-media-player-stub')).toBeNull();
      expect(screen.getByTestId('entity-view-stacked-photo').className).toContain(
        '@min-[1024px]:w-1/2'
      );
    });
  });

  it('clamps the title to two lines and keeps the full text reachable', async () => {
    const long =
      'Budget interview with the Finance Minister on the spring statement, the deficit and the road to the autumn budget';
    route({
      definition: stacked([{ id: 'body-1', component: 'timeline' }]),
      entity: { entityTypeId: 'interview', name: long, metadata: {} },
    });
    renderRoute();
    await awaitHeader();

    const title = screen.getByTestId('entity-view-title');
    expect(title.className).toContain('line-clamp-2');
    expect(title).toHaveAttribute('title', long);
    expect(title).toHaveTextContent(long);
  });

  it('renders a description bound as the subtitle ONCE, not in both slots', async () => {
    route({
      definition: body({
        arrangement: 'stacked',
        header: { subtitleBindings: ['description'] },
        sections: [{ id: 'body-1', component: 'timeline' }],
      }),
      entity: LOCATION_ENTITY,
    });
    renderRoute();
    await awaitHeader();

    expect(screen.getByTestId('entity-view-subtitle')).toHaveTextContent(
      'Primary sound stage on the historic studio lot.'
    );
    expect(screen.queryByTestId('entity-view-stacked-description')).not.toBeInTheDocument();
  });

  it('still renders the convention description when the subtitle is a DIFFERENT field', async () => {
    route({
      definition: stacked([{ id: 'body-1', component: 'timeline' }]),
      entity: { ...LOCATION_ENTITY, metadata: { ...LOCATION_ENTITY.metadata, role: 'Stage' } },
    });
    renderRoute();
    await awaitHeader();

    expect(screen.getByTestId('entity-view-stacked-description')).toHaveTextContent(
      'Primary sound stage on the historic studio lot.'
    );
  });

  describe('an interview summary', () => {
    const SUMMARY =
      'The Finance Minister defended the spring statement against claims it favours ' +
      'landlords. She said borrowing would fall by two billion next year and rejected a ' +
      'windfall tax. She would not commit to a date for the autumn budget.';

    it('renders the full multi-sentence description, unclamped', async () => {
      route({
        definition: stacked([{ id: 'body-1', component: 'timeline' }]),
        entity: {
          entityTypeId: 'interview',
          name: 'Budget interview',
          metadata: {
            'entity.interview': {
              description: SUMMARY,
              summaryStatus: 'summarized',
            },
          },
        },
      });
      renderRoute();
      await awaitHeader();

      const description = screen.getByTestId('entity-view-stacked-description');
      expect(description).toHaveTextContent(SUMMARY);
      expect(description.className).not.toContain('line-clamp');
      expect(description.className).toContain('whitespace-pre-line');
      // A summarized interview needs no note.
      expect(screen.queryByTestId('entity-view-summary-note')).not.toBeInTheDocument();
    });

    it.each([
      ['not_run', 'closed_without_model', 'closed_without_model'],
      ['skipped', 'transcript_unavailable', 'transcript_unavailable'],
      ['skipped', 'summary_rejected', 'summary_rejected'],
      ['skipped', 'model_error', 'model_error'],
      ['skipped', 'disabled', 'disabled'],
      ['skipped', 'something_new', 'other'],
      ['skipped', undefined, 'other'],
    ])('says why there is no summary (%s / %s)', async (summaryStatus, summaryReason, expected) => {
      route({
        definition: stacked([{ id: 'body-1', component: 'timeline' }]),
        entity: {
          entityTypeId: 'interview',
          name: 'Budget interview',
          metadata: {
            description: 'Interviewer hands over to the guest',
            summaryStatus,
            ...(summaryReason !== undefined ? { summaryReason } : {}),
          },
        },
      });
      renderRoute();
      await awaitHeader();

      expect(screen.getByTestId('entity-view-summary-note')).toHaveTextContent(
        `DETAIL.SUMMARY_NOT_GENERATED.${expected.toUpperCase()}`
      );
    });

    it.each(['pending', 'summarized'])('shows no note while %s', async (summaryStatus) => {
      route({
        definition: stacked([{ id: 'body-1', component: 'timeline' }]),
        entity: {
          entityTypeId: 'interview',
          name: 'Budget interview',
          metadata: { description: SUMMARY, summaryStatus },
        },
      });
      renderRoute();
      await awaitHeader();

      expect(screen.queryByTestId('entity-view-summary-note')).not.toBeInTheDocument();
    });
  });

  it('omits the description and the whole address line when the entity carries neither', async () => {
    route({
      definition: stacked([{ id: 'body-1', component: 'timeline' }]),
      entity: { entityTypeId: 'location', name: 'Bare', metadata: {} },
    });
    renderRoute();
    await awaitHeader();

    expect(screen.queryByTestId('entity-view-stacked-description')).not.toBeInTheDocument();
    expect(screen.queryByTestId('entity-view-stacked-address')).not.toBeInTheDocument();
    // The title still renders — a partial header, never a blank one.
    expect(screen.getByTestId('entity-view-title')).toHaveTextContent('Bare');
  });

  it('does NOT read the removed latitude/longitude string convention', async () => {
    // The location-edit work removed the field-name fallback:
    // top-level `latitude`/`longitude` strings are just metadata now, and a section
    // that binds no geo field plots nothing. The line still renders its timezone.
    route({
      definition: stacked([{ id: 'body-1', component: 'timeline' }]),
      entity: {
        entityTypeId: 'location',
        name: 'Legacy',
        metadata: { latitude: '34.1025', longitude: '-118.3263', timezone: 'PT' },
      },
    });
    renderRoute();
    await awaitHeader();

    expect(screen.queryByTestId('entity-view-stacked-coordinates')).not.toBeInTheDocument();
    expect(screen.queryByTestId('entity-view-header-map')).not.toBeInTheDocument();
    expect(screen.getByTestId('entity-view-stacked-timezone')).toHaveTextContent('PT');
  });

  // The header map
  //
  // Replaces the former "map preview" minimap: the stacked header now renders the
  // REAL interactive location map on its right, and `ViewComposition` drops the
  // redundant `map` section from the content region below. `MapTile` is stubbed
  // (see top-of-file mock) and `getMapStyleUrl` returns a fixed proxy URL.

  // A plottable location: a compiled geoPoint under the type's namespace — the one
  // shape `geoPointOf` reads. Numeric strings are accepted for the members (the
  // parser coerces), which is how a seeded value arrives.
  const PLOTTABLE_LOCATION = {
    entityTypeId: 'location',
    name: 'Los Angeles Studio A',
    metadata: {
      address: '555 Studio Way, Los Angeles, CA 90028',
      timezone: 'PT (UTC−8)',
      [LOCATION_NS]: { coordinates: { lat: '34.1025', lon: '-118.3263' } },
    },
  };

  it('renders the interactive header map for an entity with a coordinate', async () => {
    route({
      definition: stacked([{ id: 'body-1', component: 'timeline' }, GEO_MAP_SECTION]),
      entity: PLOTTABLE_LOCATION,
      resolvableTypes: LOCATION_GEO_TYPES,
    });
    renderRoute();
    await awaitHeader();

    const map = screen.getByTestId('entity-view-header-map');
    expect(map).toBeInTheDocument();
    // The map plots the entity's parsed coordinate — the same fact the address line
    // shows.
    const stub = screen.getByTestId('maplibre-map-stub');
    expect(Number(stub.getAttribute('data-lat'))).toBeCloseTo(34.1025, 3);
    expect(Number(stub.getAttribute('data-lon'))).toBeCloseTo(-118.3263, 3);
    // No leftover minimap preview.
    expect(screen.queryByTestId('entity-view-minimap')).not.toBeInTheDocument();
  });

  it('gives the header map two fifths of the header, wider than tall', async () => {
    route({
      definition: stacked([{ id: 'body-1', component: 'timeline' }, GEO_MAP_SECTION]),
      entity: PLOTTABLE_LOCATION,
      resolvableTypes: LOCATION_GEO_TYPES,
    });
    renderRoute();
    await awaitHeader();

    const map = screen.getByTestId('entity-view-header-map');
    expect(map).toHaveAttribute('data-map-size', 'wide');
    expect(map.className).toContain('@min-[1024px]:w-2/5');
    expect(map.className).toContain('aspect-[5/4]');
    expect(map.className).not.toContain('aspect-square');
  });

  it('keeps the header map a compact square beside feature-size media', async () => {
    // A `feature` key art already claims the left half; a wide map beside it would
    // leave the title no room, so the map keeps its compact square there.
    route({
      definition: body({
        arrangement: 'stacked',
        header: { mediaSize: 'feature', aspect: '16:9' },
        sections: [{ id: 'body-1', component: 'timeline' }, GEO_MAP_SECTION],
      }),
      entity: PLOTTABLE_LOCATION,
      resolvableTypes: LOCATION_GEO_TYPES,
    });
    renderRoute();
    await awaitHeader();

    const map = screen.getByTestId('entity-view-header-map');
    expect(map).toHaveAttribute('data-map-size', 'compact');
    expect(map.className).toContain('aspect-square');
    expect(map.className).not.toContain('@min-[1024px]:w-2/5');
  });

  it('renders the header map from a namespaced geoPoint field (the modern shape)', async () => {
    // A location authored the MODERN way: a compiled `geoPoint` field stored under
    // its schema namespace (metadata[schemaId].coordinates = {lat, lon}), NOT the
    // legacy top-level latitude/longitude strings. The header used to pass a no-op
    // isGeoField and ran the legacy arm only, so this entity rendered NO map. The
    // header now classifies the map section's bound fields against capabilities.
    route({
      definition: stacked([
        { id: 'body-1', component: 'timeline' },
        { id: 'where', component: 'map', label: 'Where', bindings: { fields: ['coordinates'] } },
      ]),
      entity: {
        entityTypeId: 'location',
        name: 'Modern HQ',
        metadata: {
          'sch-system-entity-location': { coordinates: { lat: '37.422', lon: '-122.0841' } },
        },
      },
      resolvableTypes: { location: { keys: { coordinates: { type: 'geoPoint' } } } },
    });
    renderRoute();
    await awaitHeader();

    expect(await screen.findByTestId('entity-view-header-map')).toBeInTheDocument();
    const stub = screen.getByTestId('maplibre-map-stub');
    expect(Number(stub.getAttribute('data-lat'))).toBeCloseTo(37.422, 3);
    expect(Number(stub.getAttribute('data-lon'))).toBeCloseTo(-122.0841, 3);
  });

  it('renders no header map when the entity has no coordinate', async () => {
    route({
      definition: stacked([{ id: 'body-1', component: 'timeline' }]),
      // Address + timezone but no lat/lon.
      entity: {
        entityTypeId: 'location',
        name: 'No Coordinate',
        metadata: { address: '1 Nowhere', timezone: 'PT' },
      },
    });
    renderRoute();
    await awaitHeader();
    expect(screen.queryByTestId('entity-view-header-map')).not.toBeInTheDocument();
  });

  it('drops the redundant content-region map section (map lives in the header)', async () => {
    route({
      definition: stacked([{ id: 'body-1', component: 'timeline' }, GEO_MAP_SECTION]),
      entity: PLOTTABLE_LOCATION,
      resolvableTypes: LOCATION_GEO_TYPES,
    });
    renderRoute();
    await awaitHeader();

    // The map moved to the header; the content region must not ALSO render it, so no
    // second live basemap for one coordinate.
    expect(screen.getByTestId('entity-view-header-map')).toBeInTheDocument();
    expect(screen.queryByTestId('view-section-where')).not.toBeInTheDocument();
    expect(screen.queryByTestId('view-section-skeleton-where')).not.toBeInTheDocument();
  });
});

// Telemetry

describe("the 'header' region marker", () => {
  /**
   * `ViewRegion` declared `'header'` from the start with nothing calling it; the rail wired
   * `'identity-rail'`. This is the last of the three, and the point of the assertion
   * is that the region NAME reaching the sink is `'header'` — a copy-paste of the
   * identity-rail call site would emit the wrong one and look fine.
   */
  it('emits a render-complete measure named header', async () => {
    route({ definition: RAIL_ONLY });
    renderRoute();
    await awaitHeader();

    await waitFor(() =>
      expect(
        mockLogger.info.mock.calls.some(
          ([message, context]) =>
            String(message).includes('region render complete') &&
            (context as { region?: string })?.region === 'header'
        )
      ).toBe(true)
    );
  });
});

// Rule: the location editor is reachable from the header map
//
// The stacked arrangement moves the map into the header and ViewComposition drops the
// content-region MapSection that used to carry the edit control, so on the shipped
// location view the header map is the only place to open the editor.
describe('Rule: edit-location affordance on the header map', () => {
  const LOCATION_NS = 'sch-system-entity-location';
  const stacked = (sections: ViewDefinitionBody['sections']) =>
    body({ arrangement: 'stacked', sections });
  const GEO_MAP_SECTION = {
    id: 'where',
    component: 'map',
    label: 'Where',
    bindings: { fields: ['coordinates'] },
  };
  const located = {
    entityTypeId: 'location',
    name: 'HQ',
    metadata: { [LOCATION_NS]: { coordinates: { lat: 37.42, lon: -122.08 } } },
  };
  const locationCatalog = () =>
    entityTypes([
      {
        id: 'location',
        displayName: 'Location',
        pluralDisplayName: 'Locations',
        icon: 'map-pin',
        sourceSchemaId: LOCATION_NS,
      },
    ]);

  it('shows Edit location when the type has an editable geoPoint AND the caller can write', async () => {
    route({
      definition: stacked([{ id: 'body-1', component: 'timeline' }, GEO_MAP_SECTION]),
      entity: located,
      types: locationCatalog(),
      resolvableTypes: {
        location: { keys: { coordinates: { type: 'geoPoint', editable: true } } },
      },
      capabilities: { '*': { write: true } },
    });
    renderRoute();
    await awaitHeader();
    expect(await screen.findByTestId('entity-view-header-map-edit')).toBeInTheDocument();
  });

  it('offers Add location when the entity has NO coordinate but the caller can write', async () => {
    route({
      definition: stacked([{ id: 'body-1', component: 'timeline' }, GEO_MAP_SECTION]),
      // No coordinate anywhere — the header map cannot render, so the add affordance
      // is the only entry point (there is no content-region map card on stacked).
      entity: { entityTypeId: 'location', name: 'Unplaced', metadata: {} },
      types: locationCatalog(),
      resolvableTypes: {
        location: { keys: { coordinates: { type: 'geoPoint', editable: true } } },
      },
      capabilities: { '*': { write: true } },
    });
    renderRoute();
    await awaitHeader();
    expect(await screen.findByTestId('entity-view-header-map-add')).toBeInTheDocument();
    expect(screen.queryByTestId('entity-view-header-map')).not.toBeInTheDocument();
  });

  it('hides Edit location without the write grant (deny-by-default)', async () => {
    route({
      definition: stacked([{ id: 'body-1', component: 'timeline' }, GEO_MAP_SECTION]),
      entity: located,
      types: locationCatalog(),
      resolvableTypes: {
        location: { keys: { coordinates: { type: 'geoPoint', editable: true } } },
      },
      capabilities: {},
    });
    renderRoute();
    await awaitHeader();
    await waitFor(() => expect(screen.getByTestId('entity-view-header-map')).toBeInTheDocument());
    expect(screen.queryByTestId('entity-view-header-map-edit')).not.toBeInTheDocument();
  });
});
