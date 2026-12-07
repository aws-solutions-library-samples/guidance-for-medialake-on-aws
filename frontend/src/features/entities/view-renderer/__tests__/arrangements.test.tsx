/**
 * Both arrangements, rendered.
 *
 * Integration rather than unit: `layout.test.ts` already pins the algebra, so what
 * is worth asserting here is the DOM the algebra produces — where sections land,
 * which chrome exists, and the two invariants the engine handed over:
 *
 * - the `contentRegion` ref element (`data-testid="entity-view-content-region"`)
 *   must CONTAIN every content-region section, because `observeContentRegionLcp`
 *   attributes LCP by DOM containment and fails silently otherwise;
 * - `visibleSections()` upstream stays the only visibility filter.
 *
 * Real QueryClient, real hooks, real registry; only the HTTP layer, the logger, i18n
 * and the legacy screen are stubbed.
 */

import { render, screen, waitFor } from '@testing-library/react';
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

vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));

vi.mock('../../components/LegacyEntityDetail', () => ({
  LegacyEntityDetail: ({ entityId }: { entityId: string }) => (
    <div data-testid="legacy-fallback">{entityId}</div>
  ),
}));

import { EntityViewRoute } from '../EntityViewRoute';
import {
  ANCHOR_SCROLL_MARGIN_TOP,
  JUMP_BAR_HEIGHT_PX,
  RAIL_MAX_HEIGHT_VAR,
  READER_RAIL_MAX_HEIGHT,
  TOP_CHROME_HEIGHT_PX,
  TOP_CHROME_HEIGHT_VAR,
  groupAnchorId,
} from '../anchors';
import { SCROLL_SPY_ROOT_MARGIN, scrollSpyRootMargin } from '../useScrollSpy';
import {
  ENTITY_ID,
  ENTITY_PAYLOAD,
  body,
  envelope,
  installDriveableObserver,
  intersect,
  resolved,
  summary,
} from './viewFixtures';
import type { ViewDefinitionBody } from '../types';
import { PAGE_CONTAINER_CLASS } from '../anchors';

function route(definition: ViewDefinitionBody) {
  mockGet.mockImplementation((url: string) => {
    if (url.startsWith('entity-views/resolve')) {
      return Promise.resolve(envelope(resolved(definition)));
    }
    if (url.endsWith('/context-summary')) return Promise.resolve(summary());
    return Promise.resolve(ENTITY_PAYLOAD);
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

/** Two groups with two members each — the shape that produces bands AND a bar. */
const GROUPED = body({
  groups: [
    { id: 'overview', label: 'Overview' },
    { id: 'related', label: 'Related entities', chipLabel: 'Related' },
  ],
  sections: [
    { id: 'o1', component: 'metadata-table', label: 'Details', placement: { group: 'overview' } },
    { id: 'o2', component: 'help-block', label: 'Help', placement: { group: 'overview' } },
    {
      id: 'r1',
      component: 'relationship-list',
      label: 'Locations',
      placement: { group: 'related', zone: 'a' },
    },
    {
      id: 'r2',
      component: 'graph-launcher',
      label: 'Graph',
      placement: { group: 'related', zone: 'b' },
    },
  ],
});

beforeEach(() => {
  vi.clearAllMocks();
  installDriveableObserver();
});

const awaitRenderer = () =>
  waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());

const skeletons = () =>
  Array.from(document.querySelectorAll('[data-testid^="view-section-skeleton-"]'));

/**
 * Mount every still-deferred section.
 *
 * Only the first two content-region sections render eagerly (see
 * `LazySection.EAGER_SECTION_COUNT`), and jsdom's observer never fires by itself —
 * so a structural assertion about a *rendered* section past the second one has to
 * drive the observer first. Lazy-load behaviour itself is pinned in
 * `lazyLoad.test.tsx`; here it is only a precondition.
 */
async function revealDeferredSections() {
  for (const skeleton of skeletons()) intersect(skeleton);
  await waitFor(() => expect(skeletons()).toHaveLength(0));
}

describe('arrangement: rail (A)', () => {
  it('renders the 300px sticky identity rail beside a flex-1 content region', async () => {
    route(
      body({
        sections: [
          { id: 'rail-meta', component: 'metadata-table', placement: { rail: true } },
          { id: 'body-1', component: 'timeline' },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();

    expect(screen.getByTestId('entity-view-renderer')).toHaveAttribute('data-arrangement', 'rail');
    const rail = screen.getByTestId('entity-view-identity-rail');
    // Fixed 300px column, pinned — page content, NOT a SidePanel dock.
    expect(rail).toHaveClass('@min-[1024px]:w-[300px]');
    expect(rail).toHaveClass('@min-[1024px]:sticky');
    expect(rail).toHaveClass('@min-[1024px]:shrink-0');
    // The rail section renders IN the rail, not in the content region.
    expect(rail).toContainElement(screen.getByTestId('view-section-rail-meta'));
    expect(screen.getByTestId('entity-view-content-region')).not.toContainElement(
      screen.getByTestId('view-section-rail-meta')
    );
  });

  /**
   * Renamed and re-pointed. The old row was `is NOT its own scroll container` and
   * asserted the rail carried no `overflow-y`, which pinned a real bug: a `sticky`
   * box taller than the scrollport pins at its `top` and NEVER unsticks, so
   * everything below the fold inside it was permanently unreachable. The header work adds
   * key art, title, subtitle and status chips to this same 300px column.
   *
   * What is actually true, and what this row now pins: the PAGE still has exactly
   * one scroller (`AppLayout`'s `<main>` — nothing here nests a second one), and the
   * rail column is height-bounded with its own inner scroller above `lg`, which is a
   * different thing from the mock's page-level double scrollbar.
   */
  it('bounds the rail column with its own scroller instead of nesting a second page scroller', async () => {
    route(body({ sections: [{ id: 'rail-meta', component: 'map', placement: { rail: true } }] }));
    renderRoute();
    await awaitRenderer();

    const rail = screen.getByTestId('entity-view-identity-rail');
    // Bounded, and scrolling internally, only where it is a pinned column.
    expect(rail).toHaveClass('@min-[1024px]:overflow-y-auto');
    /*
      The ceiling is a PROPERTY now, and the reader's page publishes the old expression as its
      value. It moved because the cap's job is to be the SCROLLPORT's height, and
      `100vh - chrome` only names that box on this page — in the view builder's preview, whose
      scroller is nested in a workspace, it named a box several hundred pixels taller than the
      one the rail lives in.
    */
    expect(rail).toHaveClass(`@min-[1024px]:max-h-[var(${RAIL_MAX_HEIGHT_VAR})]`);
    expect(
      screen.getByTestId('entity-view-renderer').style.getPropertyValue(RAIL_MAX_HEIGHT_VAR)
    ).toBe(READER_RAIL_MAX_HEIGHT);
    expect(READER_RAIL_MAX_HEIGHT).toBe('calc(100vh - var(--ev-top-chrome-h))');
    // Below `lg` it folds into the page flow, where a cap would be a tiny scroller.
    expect(rail.className).not.toMatch(/(?:^|\s)(?:max-h|overflow-y)-/);

    // The bounded column is the ONLY vertical scroller the renderer introduces —
    // no page-level second scrollbar inside `AppLayout`'s `<main>`.
    const scrollers = Array.from(
      screen
        .getByTestId('entity-view-renderer')
        .querySelectorAll('[class*="overflow-y-auto"], [class*="overflow-y-scroll"]')
    );
    expect(scrollers).toEqual([rail]);
  });

  /**
   * Below `lg` the rail folds into a stacked identity block ABOVE the
   * content. That is the wrapper's `flex-col lg:flex-row` — and it only puts the
   * folded block above rather than below because the rail PRECEDES the content
   * region in DOM order. Pure CSS, no JS, no `matchMedia`.
   */
  it('folds the rail above the content below lg, by DOM order and flex direction', async () => {
    route(
      body({
        sections: [
          { id: 'rail-meta', component: 'metadata-table', placement: { rail: true } },
          { id: 'body-1', component: 'timeline' },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();

    // The rail's own parent, not `firstElementChild`: since the header row landed, the first
    // child of the renderer root is the page header row, which is a SIBLING of the
    // arrangement wrapper (see `header.test.tsx` for why it has to be).
    const wrapper = screen.getByTestId('entity-view-identity-rail').parentElement as HTMLElement;
    expect(wrapper).toHaveClass('flex');
    expect(wrapper).toHaveClass('flex-col');
    expect(wrapper).toHaveClass('@min-[1024px]:flex-row');

    const rail = screen.getByTestId('entity-view-identity-rail');
    const region = screen.getByTestId('entity-view-content-region');
    expect(wrapper).toContainElement(rail);
    // Node.DOCUMENT_POSITION_FOLLOWING — the region comes after the rail.
    expect(rail.compareDocumentPosition(region) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  /**
   * Re-decided later. The column was first omitted when the definition
   * placed nothing in it, because an empty 300px column is dead chrome. The column
   * now always carries the identity content (key art, `h1`, subtitle, status
   * chips), so it is never empty and is therefore unconditional — the old
   * `queryByTestId(...).not.toBeInTheDocument()` row would now assert the absence
   * of the page's own title.
   */
  it('renders the rail column even when the definition places no section in it', async () => {
    route(body({ sections: [{ id: 'body-1', component: 'timeline' }] }));
    renderRoute();
    await awaitRenderer();

    const rail = screen.getByTestId('entity-view-identity-rail');
    expect(rail).toContainElement(screen.getByTestId('entity-view-rail-identity'));
    // Unconditional, but still not carrying a section it was not given.
    expect(rail.querySelector('[data-testid^="view-section-"]')).toBeNull();
  });

  it('stacks a band members full-width — zones do not apply in rail', async () => {
    route(GROUPED);
    renderRoute();
    await awaitRenderer();
    expect(screen.queryByTestId('view-zone-grid')).not.toBeInTheDocument();
    expect(screen.getByTestId('view-group-overview')).toContainElement(
      screen.getByTestId('view-section-o2')
    );
  });

  /** The original shell capped the page at 1024px, which would squeeze the rail. */
  it('drops max-w-5xl from the 1.9 outer container', async () => {
    route(GROUPED);
    renderRoute();
    await awaitRenderer();
    expect(screen.getByTestId('entity-view-renderer')).not.toHaveClass('max-w-5xl');
  });
});

describe('arrangement: stacked (B)', () => {
  it('renders each band with its OWN two-column zone grid', async () => {
    route(body({ ...GROUPED, arrangement: 'stacked' }));
    renderRoute();
    await awaitRenderer();
    await revealDeferredSections();

    expect(screen.getByTestId('entity-view-renderer')).toHaveAttribute(
      'data-arrangement',
      'stacked'
    );
    // Each band owns its own grid — queried within the band, because there is one
    // per band rather than one per page.
    const relatedBand = screen.getByTestId('view-group-related');
    const grid = relatedBand.querySelector('[data-testid="view-zone-grid"]');
    expect(grid).not.toBeNull();
    expect(grid).toHaveClass('@min-[1024px]:grid-cols-2');
    expect(grid).toHaveAttribute('data-zone-collapsed', 'false');
    // Zone a holds `r1`, zone b holds `r2`.
    expect(relatedBand.querySelector('[data-testid="view-zone-a"]')).toContainElement(
      screen.getByTestId('view-section-r1')
    );
    expect(relatedBand.querySelector('[data-testid="view-zone-b"]')).toContainElement(
      screen.getByTestId('view-section-r2')
    );

    // And the overview band, whose members are both in zone a, collapsed.
    const overviewGrid = screen
      .getByTestId('view-group-overview')
      .querySelector('[data-testid="view-zone-grid"]');
    expect(overviewGrid).toHaveAttribute('data-zone-collapsed', 'true');
  });

  /**
   * An all-hidden zone "collapses entirely and renders no chrome". Zones have
   * no chrome of their own, so reflowing the grid IS the collapse.
   */
  it('collapses to a single column when only one zone has visible members', async () => {
    route(
      body({
        arrangement: 'stacked',
        groups: [{ id: 'overview', label: 'Overview' }],
        sections: [
          { id: 'a1', component: 'metadata-table', placement: { group: 'overview', zone: 'a' } },
          { id: 'a2', component: 'help-block', placement: { group: 'overview', zone: 'a' } },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();

    const grid = screen.getByTestId('view-zone-grid');
    expect(grid).toHaveAttribute('data-zone-collapsed', 'true');
    expect(grid).toHaveClass('grid-cols-1');
    expect(grid).not.toHaveClass('@min-[1024px]:grid-cols-2');
    expect(screen.queryByTestId('view-zone-b')).not.toBeInTheDocument();
  });

  /**
   * **The contract cannot express a zone on an ungrouped section.**
   * `$defs.section.properties.placement` is a two-branch `oneOf`, both
   * `additionalProperties: false`, and the zone/span branch **requires `group`**. So
   * a section with no group cannot state `zone: 'b'`, `zoneOf` defaults it to `'a'`,
   * and a WELL-FORMED groupless stacked view therefore always collapses to a single
   * column. That is the reachable behaviour, and it is what this row asserts.
   *
   * the design system's Location reference composition assigns zone A / zone B on a groupless
   * view (two sections in A, four in B), which this schema cannot represent — recorded as
   * a known blocker, not papered over here.
   */
  it('renders ONE page-level zone grid on a groupless stacked view, collapsed to a single column', async () => {
    route(
      body({
        arrangement: 'stacked',
        sections: [
          { id: 'left', component: 'timeline' },
          { id: 'alsoleft', component: 'metadata-table' },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();
    await revealDeferredSections();

    // No bands, no bar — and one grid at page level.
    expect(screen.queryByTestId('entity-view-jump-bar')).not.toBeInTheDocument();
    const grids = screen.getAllByTestId('view-zone-grid');
    expect(grids).toHaveLength(1);

    // Everything an author CAN place on a groupless view lands in zone a, so the
    // grid is single-column and zone b does not exist.
    expect(grids[0]).toHaveAttribute('data-zone-collapsed', 'true');
    expect(grids[0]).toHaveClass('grid-cols-1');
    expect(grids[0]).not.toHaveClass('@min-[1024px]:grid-cols-2');
    expect(screen.queryByTestId('view-zone-b')).not.toBeInTheDocument();
    for (const id of ['left', 'alsoleft']) {
      expect(screen.getByTestId('view-zone-a')).toContainElement(
        screen.getByTestId(`view-section-${id}`)
      );
    }
  });

  /**
   * The MALFORMED path, named as such. `placement: {group: 'nope', zone: 'b'}` is
   * schema-valid (nothing enforces referential integrity) but semantically broken,
   * and it is the only way a page-level grid gets two populated columns today. The
   * renderer tolerates it — the section renders, trailing, with one warning — rather
   * than dropping configured content.
   */
  it('tolerates a dangling group reference that names zone b, and warns', async () => {
    route(
      body({
        arrangement: 'stacked',
        sections: [
          { id: 'left', component: 'timeline' },
          { id: 'right', component: 'metadata-table', placement: { group: 'nope', zone: 'b' } },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();
    await revealDeferredSections();

    expect(screen.getAllByTestId('view-zone-grid')).toHaveLength(1);
    expect(screen.getByTestId('view-zone-a')).toContainElement(
      screen.getByTestId('view-section-left')
    );
    expect(screen.getByTestId('view-zone-b')).toContainElement(
      screen.getByTestId('view-section-right')
    );
    expect(
      mockLogger.warn.mock.calls.some(([message]) => String(message).includes('undeclared group'))
    ).toBe(true);
  });

  /**
   * The symmetric case, asserted rather than claimed. The layout rule names the
   * all-hidden zone; everything landing in zone `b` reflows the same way, because
   * rendering an empty LEFT column would be exactly the dead chrome the layout rule removes.
   * Reachable through the contract, unlike the groupless case above: a grouped
   * section may state its zone.
   */
  it('collapses to a single column when everything is in zone b, dropping zone a', async () => {
    route(
      body({
        arrangement: 'stacked',
        groups: [{ id: 'overview', label: 'Overview' }],
        sections: [
          { id: 'b1', component: 'metadata-table', placement: { group: 'overview', zone: 'b' } },
          { id: 'b2', component: 'help-block', placement: { group: 'overview', zone: 'b' } },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();

    const grid = screen.getByTestId('view-zone-grid');
    expect(grid).toHaveAttribute('data-zone-collapsed', 'true');
    expect(grid).toHaveClass('grid-cols-1');
    expect(grid).not.toHaveClass('@min-[1024px]:grid-cols-2');
    expect(screen.queryByTestId('view-zone-a')).not.toBeInTheDocument();
    expect(screen.getByTestId('view-zone-b')).toContainElement(
      screen.getByTestId('view-section-b1')
    );
  });

  /**
   * A `{rail: true}` placement is inert in a stacked view but still configured
   * content. Dropping it is the one thing this renderer may not do.
   */
  it('renders an inert rail placement as a leading content block, and warns', async () => {
    route(
      body({
        arrangement: 'stacked',
        sections: [
          { id: 'inert', component: 'metadata-table', placement: { rail: true } },
          { id: 'body-1', component: 'timeline' },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();

    expect(screen.queryByTestId('entity-view-identity-rail')).not.toBeInTheDocument();
    const region = screen.getByTestId('entity-view-content-region');
    expect(region).toContainElement(screen.getByTestId('view-section-inert'));
    // Leading: first in the region, before the rest of the composition.
    const rendered = screen.getAllByTestId(/^view-section-/);
    expect(rendered[0]).toHaveAttribute('data-testid', 'view-section-inert');
    expect(
      mockLogger.warn.mock.calls.some(([message]) =>
        String(message).includes('rail placement in a stacked view is inert')
      )
    ).toBe(true);
  });

  /**
   * The governance panels are not a property of the RAIL, they are a property of the page.
   *
   * This arrangement has no rail to hang them on, and for a while that meant a person view
   * authored as stacked — or built from the `custom` archetype, which is stacked — simply
   * did not show the identity's stored faces or evidence bindings. Same defect as mounting
   * them only on the legacy screen, one level down.
   *
   * Outside the content region on purpose: they are not sections, and the region's contract
   * is that it holds every content-region section and attributes its own LCP.
   */
  it('mounts the identity governance panels with no rail to put them in', async () => {
    route(body({ arrangement: 'stacked', sections: [{ id: 'body-1', component: 'timeline' }] }));
    renderRoute();
    await awaitRenderer();

    expect(screen.queryByTestId('entity-view-identity-rail')).not.toBeInTheDocument();
    const faces = await screen.findByText('FACES.TITLE');
    expect(faces).toBeInTheDocument();
    expect(screen.getByTestId('entity-view-content-region')).not.toContainElement(faces);
  });
});

describe('the content-region invariant (LCP attribution)', () => {
  it('contains EVERY content-region section, in both arrangements', async () => {
    for (const arrangement of ['rail', 'stacked'] as const) {
      vi.clearAllMocks();
      route(body({ ...GROUPED, arrangement }));
      const { unmount } = renderRoute();
      await awaitRenderer();
      await revealDeferredSections();

      const region = screen.getByTestId('entity-view-content-region');
      for (const id of ['o1', 'o2', 'r1', 'r2']) {
        expect(region, arrangement).toContainElement(screen.getByTestId(`view-section-${id}`));
      }
      // The bar is a SIBLING above the region, so bar text can never win its LCP.
      expect(region).not.toContainElement(screen.getByTestId('entity-view-jump-bar'));
      unmount();
    }
  });
});

describe('group bands', () => {
  it('gives a multi-section group a band label with tabindex="-1" and the anchor id', async () => {
    route(GROUPED);
    renderRoute();
    await awaitRenderer();

    const band = screen.getByTestId('view-group-band-overview');
    expect(band).toHaveAttribute('id', groupAnchorId('overview'));
    expect(band).toHaveAttribute('tabindex', '-1');
    expect(screen.getByTestId('view-group-overview')).toHaveAttribute('role', 'group');
    expect(screen.getByTestId('view-group-overview')).toHaveAttribute(
      'aria-labelledby',
      groupAnchorId('overview')
    );
  });

  /** DESIGN: a single-section group's header collapses into the section's heading. */
  it('renders NO band for a single-section group — the anchor lands on the section heading', async () => {
    route(
      body({
        groups: [
          { id: 'solo', label: 'Solo' },
          { id: 'pair', label: 'Pair' },
        ],
        sections: [
          {
            id: 's1',
            component: 'metadata-table',
            label: 'Only one',
            placement: { group: 'solo' },
          },
          { id: 'p1', component: 'help-block', label: 'One', placement: { group: 'pair' } },
          { id: 'p2', component: 'timeline', label: 'Two', placement: { group: 'pair' } },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();

    expect(screen.queryByTestId('view-group-band-solo')).not.toBeInTheDocument();
    expect(screen.queryByTestId('view-group-solo')).not.toBeInTheDocument();
    // The group's anchor id is on the section's own <h2>.
    const heading = document.getElementById(groupAnchorId('solo'));
    expect(heading?.tagName).toBe('H2');
    expect(heading).toHaveAttribute('tabindex', '-1');
    // The multi-section group still gets a real band.
    expect(screen.getByTestId('view-group-band-pair')).toBeInTheDocument();
  });

  it('renders no band and no chrome for a group with zero visible members', async () => {
    route(
      body({
        groups: [
          { id: 'shown', label: 'Shown' },
          { id: 'allhidden', label: 'All hidden' },
        ],
        sections: [
          { id: 'v1', component: 'metadata-table', placement: { group: 'shown' } },
          { id: 'v2', component: 'help-block', placement: { group: 'shown' } },
          { id: 'h1', component: 'timeline', visible: false, placement: { group: 'allhidden' } },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();

    expect(screen.getByTestId('view-group-band-shown')).toBeInTheDocument();
    expect(screen.queryByTestId('view-group-band-allhidden')).not.toBeInTheDocument();
    // One group left, so no bar either.
    expect(screen.queryByTestId('entity-view-jump-bar')).not.toBeInTheDocument();
  });

  /**
   * The other half of the rule "**only** all-hidden groups drop chrome". The row above
   * covers all-hidden → no band; this one covers PARTIALLY hidden → the band, the
   * chip and the count all survive. Structurally guaranteed by `visibleSections()`
   * plus the `sections.length > 0` band filter, and therefore exactly the kind of
   * thing a future change to that filter would break unnoticed.
   */
  it('keeps the band, the chip and the count for a PARTIALLY hidden group', async () => {
    route(
      body({
        groups: [
          { id: 'partial', label: 'Partial' },
          { id: 'other', label: 'Other' },
        ],
        sections: [
          {
            id: 'p1',
            component: 'relationship-table',
            placement: { group: 'partial' },
            relationshipProfile: { relationshipType: 'appearsIn' },
          },
          { id: 'p2', component: 'help-block', placement: { group: 'partial' } },
          { id: 'p3', component: 'timeline', visible: false, placement: { group: 'partial' } },
          { id: 'o1', component: 'metadata-table', placement: { group: 'other' } },
          { id: 'o2', component: 'map', placement: { group: 'other' } },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();

    // Band and chip survive; the hidden member does not render.
    expect(screen.getByTestId('view-group-band-partial')).toBeInTheDocument();
    expect(screen.getByTestId('jump-chip-partial')).toBeInTheDocument();
    expect(screen.queryByTestId('view-section-p3')).not.toBeInTheDocument();
    expect(screen.queryByTestId('view-section-skeleton-p3')).not.toBeInTheDocument();
    // And the count is still published — a countable member is present, so it is a
    // real zero rather than an absent badge.
    await waitFor(() => expect(screen.getByTestId('view-group-count-partial')).toBeInTheDocument());
  });
});

describe('anchor scroll offset (the most likely visible bug in this story)', () => {
  /**
   * Two errors compound here, and both are in the value.
   *
   * the design system's `scroll-margin-top: 6px` presumes the mock's scroll model, where the
   * bar sits OUTSIDE the scroller — here the bar is sticky INSIDE `<main>`, so a
   * bare 6px parks every anchor underneath it. And `<main>` scrolling does NOT mean
   * it starts below the fixed chrome: `pt-20` positions *content*, while a sticky
   * box's rect is the scrollport's PADDING box, whose top edge is y=0 — inside
   * `TopBar`'s `top-[9px] h-[70px]` band. So the offset owes the top chrome as well
   * as the bar.
   */
  it('reserves the top chrome AND the bar height AND the 6px gap', async () => {
    route(GROUPED);
    renderRoute();
    await awaitRenderer();

    /*
      Both terms are VARIABLES now. The top chrome was a baked-in `80px` until the view builder,
      which was correct for the only host the renderer had; the view builder's preview is a
      second host with no app chrome, and it publishes 0 for the same property. The chrome's
      value on a reader's page is asserted at its declaration, two rows down.
    */
    expect(ANCHOR_SCROLL_MARGIN_TOP).toBe(
      `calc(var(${TOP_CHROME_HEIGHT_VAR}) + var(--ev-jump-bar-h) + 6px)`
    );
    expect(TOP_CHROME_HEIGHT_PX).toBe(80);
    const band = screen.getByTestId('view-group-band-overview');
    expect(band.style.scrollMarginTop).toBe(ANCHOR_SCROLL_MARGIN_TOP);
    // None of the three values this has been wrong as — including the two-term form, which
    // omitted the chrome entirely rather than making it a variable.
    expect(band.style.scrollMarginTop).not.toBe('6px');
    expect(band.style.scrollMarginTop).not.toBe('calc(var(--ev-jump-bar-h) + 6px)');
    expect(band.style.scrollMarginTop).toContain(TOP_CHROME_HEIGHT_VAR);
  });

  it('declares both layout offsets once on the renderer root, so rail anchors inherit them', async () => {
    route(GROUPED);
    renderRoute();
    await awaitRenderer();
    const root = screen.getByTestId('entity-view-renderer');
    expect(root.style.getPropertyValue('--ev-jump-bar-h')).toBe(`${JUMP_BAR_HEIGHT_PX}px`);
    expect(root.style.getPropertyValue('--ev-top-chrome-h')).toBe(`${TOP_CHROME_HEIGHT_PX}px`);
  });

  it('sizes the bar from the same constant, so the two cannot drift', async () => {
    route(GROUPED);
    renderRoute();
    await awaitRenderer();
    expect(screen.getByTestId('entity-view-jump-bar').style.height).toBe(`${JUMP_BAR_HEIGHT_PX}px`);
  });

  /**
   * The scrollspy's observation strip has the same debt as the anchor offset: its
   * negative top inset has to clear everything painted over the top of the
   * scrollport, or a band is marked active while still hidden behind the chrome.
   */
  it('insets the scrollspy strip by the top chrome plus the bar', async () => {
    expect(SCROLL_SPY_ROOT_MARGIN).toBe(
      `-${TOP_CHROME_HEIGHT_PX + JUMP_BAR_HEIGHT_PX}px 0px -65% 0px`
    );
    expect(SCROLL_SPY_ROOT_MARGIN.startsWith('-115px ')).toBe(true);
    // The reader's value IS the default, so the constant and the helper cannot drift.
    expect(scrollSpyRootMargin()).toBe(SCROLL_SPY_ROOT_MARGIN);
  });

  /**
   * The one top-chrome offset that cannot be a CSS custom property.
   *
   * An `IntersectionObserver` `rootMargin` is a JS string, so it cannot read
   * `var(--ev-top-chrome-h)` the way the other three offsets do and the number has to be
   * threaded instead. The view builder's preview scrolls its own container under no app
   * chrome and passes 0; with the reader's 80px the first chip stayed active through the
   * first 80px of that surface.
   */
  it('drops the chrome from the strip for a surface that has none', async () => {
    expect(scrollSpyRootMargin(0)).toBe(`-${JUMP_BAR_HEIGHT_PX}px 0px -65% 0px`);
    expect(scrollSpyRootMargin(0)).toBe('-35px 0px -65% 0px');
  });

  /** The rail is a sticky anchor host too, and owes the same offset. */
  it('offsets the sticky rail by the top chrome, not top-0', async () => {
    route(
      body({
        sections: [{ id: 'rail-meta', component: 'metadata-table', placement: { rail: true } }],
      })
    );
    renderRoute();
    await awaitRenderer();
    const rail = screen.getByTestId('entity-view-identity-rail');
    expect(rail).toHaveClass('@min-[1024px]:sticky');
    expect(rail).not.toHaveClass('@min-[1024px]:top-0');
    /*
      The VARIABLE, not the literal. Both resolve to 80px on a reader's page — the root
      declares the property from the same constant, which the row above asserts — and the
      indirection is what lets the view builder's preview publish 0 instead. A literal here
      pinned that surface's rail 80px below where it belonged and gave it a `100vh - 80px`
      ceiling taller than its own scrollport.
    */
    expect(rail.style.top).toBe(`var(${TOP_CHROME_HEIGHT_VAR})`);
    expect(
      screen.getByTestId('entity-view-renderer').style.getPropertyValue(TOP_CHROME_HEIGHT_VAR)
    ).toBe(`${TOP_CHROME_HEIGHT_PX}px`);
  });

  /** EXPERIENCE → a11y floor: EVERY section heading, not just group headers. */
  it('makes every section heading focusable with the same scroll offset', async () => {
    route(GROUPED);
    renderRoute();
    await awaitRenderer();

    // Every level-2 heading INSIDE a section frame, which is what the name has always
    // meant. The rail also mounts two panels OUTSIDE the composition — stored faces and
    // identity evidence — and those are `h2`s too. They are deliberately not anchor
    // targets: never placed, never grouped, never in the scrollspy, so an `id` and a
    // `tabindex` on them would advertise a jump target the bar never lists. The unscoped
    // query was only accidentally right, because until the faces panel arrived here every
    // `h2` on the page happened to be a section's.
    const headings = screen
      .getAllByRole('heading', { level: 2 })
      .filter((heading) => heading.closest('[data-testid^="view-section-"]') !== null);
    expect(headings.length).toBeGreaterThan(0);
    for (const heading of headings) {
      expect(heading).toHaveAttribute('tabindex', '-1');
      expect(heading).toHaveAttribute('id');
      expect(heading.style.scrollMarginTop).toBe(ANCHOR_SCROLL_MARGIN_TOP);
    }
  });
});

describe('the empty content region, re-decided for the rail', () => {
  /**
   * The original rule was `sections.length === 0`. With a rail in play that is wrong:
   * a populated rail with zero content sections is not an empty page.
   */
  it('renders the empty state INSIDE the region while still rendering the rail', async () => {
    route(
      body({
        sections: [
          {
            id: 'rail-1',
            component: 'metadata-table',
            label: 'Details',
            placement: { rail: true },
          },
        ],
      })
    );
    renderRoute();
    await awaitRenderer();

    const rail = screen.getByTestId('entity-view-identity-rail');
    expect(rail).toContainElement(screen.getByTestId('view-section-rail-1'));
    // Empty state lives in the region, so LCP attribution and the testid are intact.
    expect(screen.getByTestId('entity-view-content-region')).toContainElement(
      screen.getByTestId('entity-view-empty')
    );
  });

  it('still renders the empty state when the definition has no sections at all', async () => {
    route(body({ sections: [] }));
    renderRoute();
    await awaitRenderer();
    expect(screen.getByTestId('entity-view-empty')).toBeInTheDocument();
    // The rail is unconditional — a definition with no sections
    // still has an identity, so "empty content region" no longer means "empty page".
    expect(screen.getByTestId('entity-view-rail-identity')).toBeInTheDocument();
  });
});

/**
 * A zone is its own container query context.
 *
 * Every card grid's column tiers are container queries, and they resolve against the nearest
 * container-type ancestor. That was the PAGE wrapper, so a section in a half-width zone chose
 * the FULL-width column count and drew cards at roughly half the size of a full-width
 * section's on the same page — 130px beside 276px, from one shared ladder.
 */
describe('zones size their own contents', () => {
  it('declares a container on each zone, not only on the page', async () => {
    route(body({ ...GROUPED, arrangement: 'stacked' }));
    renderRoute();
    await awaitRenderer();
    await revealDeferredSections();

    const band = screen.getByTestId('view-group-related');
    expect(band.querySelector('[data-testid="view-zone-a"]')).toHaveClass(PAGE_CONTAINER_CLASS);
    expect(band.querySelector('[data-testid="view-zone-b"]')).toHaveClass(PAGE_CONTAINER_CLASS);
  });

  it('leaves the zone GRID measuring the region, so the two-up breakpoint is unchanged', async () => {
    route(body({ ...GROUPED, arrangement: 'stacked' }));
    renderRoute();
    await awaitRenderer();
    await revealDeferredSections();

    const grid = screen
      .getByTestId('view-group-related')
      .querySelector('[data-testid="view-zone-grid"]');
    expect(grid).toHaveClass('@min-[1024px]:grid-cols-2');
    expect(grid).not.toHaveClass(PAGE_CONTAINER_CLASS);
  });
});
