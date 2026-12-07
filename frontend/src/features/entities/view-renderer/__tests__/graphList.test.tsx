/**
 * The Graph Modal's List mode — one class per acceptance clause.
 *
 * The query runs for REAL (mocked at `@/shared/api`, URL-aware, not at the hook),
 * because half of this story is a claim about REQUESTS: *"with no refetch"* and
 * *"switching back to Graph preserves the session's depth/filter state"*. A mocked
 * hook cannot see a request that did or did not happen, and a `.some(...)` over the
 * call list cannot prove one was not made — so every request claim here asserts the
 * exact count of graph calls (a mocked hook is the false green this epic met four
 * times in a row).
 */

import type React from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.fn();
const mockNavigate = vi.fn();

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

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => mockNavigate,
  Link: ({ children }: { children: React.ReactNode }) => <span>{children}</span>,
}));

import { GraphModal } from '../graph/GraphModal';
import { buildGraphList, edgeRange } from '@/shared/components/graph';
import type { EntityGraph } from '../../api/graph';
import type { ViewGraphConfig } from '../types';

const ENTITY_ID = 'ent-focus';

/**
 * The radio input behind a segment's `data-testid`.
 *
 * `SegmentedGroup` composes RAC's `Radio`, which renders a real
 * `<input type="radio">` inside a visually-hidden span and puts forwarded DOM props
 * (including `data-testid`) on the wrapping `<label>`. The selected state and the
 * roving `tabindex` live on the INPUT, so state and focus assertions have to reach
 * it — asserting on the label would pass while the control said nothing.
 */
function segmentInput(testId: string): HTMLInputElement {
  return within(screen.getByTestId(testId)).getByRole('radio') as HTMLInputElement;
}

/**
 * A neighborhood with every shape the list has to render: a hop-1 neighbour, a
 * hop-1 ASSET pointing inward, a hop-2 node hanging off the neighbour (the row
 * that is unreadable without a "connected to" cell), and a node no shipped edge
 * reaches (the row an edge-only list would silently drop).
 */
/**
 * The focus id, passed EXPLICITLY to the row builder.
 *
 * `buildGraphList` no longer digs the centre out of the payload: it is shared now, and
 * the two callers name their focus differently. Passing it here is the same thing the
 * modal does with `focus.entityId`.
 */
const FOCUS_ID = ENTITY_ID;

function neighborhood(overrides: Partial<EntityGraph> = {}): EntityGraph {
  return {
    focus: { entityId: ENTITY_ID, subtype: 'person', title: 'Ana Duarte', present: true },
    nodes: [
      {
        id: ENTITY_ID,
        kind: 'entity',
        subtype: 'person',
        title: 'Ana Duarte',
        tombstone: false,
        undisplayedEdgeCount: 12,
      },
      {
        id: 'ent-studio',
        kind: 'entity',
        subtype: 'location',
        title: 'Estudio Tejo',
        tombstone: false,
        undisplayedEdgeCount: 3,
      },
      {
        id: 'asset-1',
        kind: 'asset',
        subtype: 'image',
        title: 'portrait.jpg',
        tombstone: false,
        undisplayedEdgeCount: 0,
      },
      {
        // Non-zero AND two rows: the shape that made the per-node count report twice.
        id: 'ent-lisbon',
        kind: 'entity',
        subtype: 'location',
        title: 'Lisbon',
        tombstone: false,
        undisplayedEdgeCount: 4,
      },
      {
        id: 'ent-ghost',
        kind: 'entity',
        subtype: 'location',
        title: 'Deleted Studio',
        tombstone: true,
        undisplayedEdgeCount: 0,
      },
      {
        id: 'ent-orphan',
        kind: 'entity',
        subtype: 'organization',
        title: 'Orphan Co',
        tombstone: false,
        undisplayedEdgeCount: 0,
      },
    ],
    edges: [
      {
        id: 'rel-1',
        source: ENTITY_ID,
        target: 'ent-studio',
        relationshipType: 'shotAt',
        startDate: '2024-03-04',
        endDate: '2024-07-19',
      },
      {
        id: 'rel-2',
        source: 'asset-1',
        target: ENTITY_ID,
        relationshipType: 'mentions',
        startDate: null,
        endDate: null,
      },
      {
        id: 'rel-3',
        source: 'ent-studio',
        target: 'ent-lisbon',
        relationshipType: 'partOf',
        startDate: '2019-01-01',
        endDate: null,
      },
      {
        id: 'rel-4',
        source: ENTITY_ID,
        target: 'ent-ghost',
        relationshipType: 'shotAt',
        startDate: null,
        endDate: '2021-05-05',
      },
      // Lisbon's SECOND arrival: one node, two rows — the shape that puts
      // duplicate handles in the DOM if the row keys ignore the edge.
      {
        id: 'rel-5',
        source: 'asset-1',
        target: 'ent-lisbon',
        relationshipType: 'documents',
        startDate: null,
        endDate: null,
      },
    ],
    truncation: {
      nodes: { loaded: 6, total: 214, cap: 500, truncated: true },
      edgePageSize: 25,
    },
    ...overrides,
  };
}

const TYPE_CATALOG = {
  data: {
    items: [
      { id: 'person', displayName: 'Person', icon: 'user' },
      { id: 'location', displayName: 'Location', icon: 'map-pin' },
      { id: 'organization', displayName: 'Organization', icon: 'building' },
    ],
  },
};

/** Only the graph reads — the type catalog is a separate, page-independent query. */
function graphCalls(): string[] {
  return mockGet.mock.calls.map((call) => String(call[0])).filter((url) => url.includes('/graph'));
}

function mountModal(
  graph: ViewGraphConfig | null = { enabled: true, defaultDepth: 2, allowedDepths: [1, 2, 3] },
  onClose = vi.fn()
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const view = render(
    <QueryClientProvider client={client}>
      <GraphModal entityId={ENTITY_ID} isOpen onClose={onClose} graph={graph} />
    </QueryClientProvider>
  );
  return { ...view, onClose };
}

async function mountAndSwitchToList() {
  const mounted = mountModal();
  await screen.findByTestId('graph-canvas');
  await userEvent.click(screen.getByTestId('graph-view-list'));
  await screen.findByTestId('graph-list');
  return mounted;
}

beforeEach(() => {
  mockGet.mockReset();
  mockNavigate.mockReset();
  mockGet.mockImplementation((url: string) =>
    Promise.resolve(url.includes('entities/types') ? TYPE_CATALOG : { data: neighborhood() })
  );
});

describe('the Graph | List toggle', () => {
  it('renders both segments and opens on Graph', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');

    expect(segmentInput('graph-view-graph')).toBeChecked();
    expect(segmentInput('graph-view-list')).not.toBeChecked();
    expect(screen.queryByTestId('graph-list')).not.toBeInTheDocument();
  });

  it('is a radiogroup of radios — not aria-pressed toggles, not aria-current links', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');

    // `aria-pressed` would model the two segments as independent toggles and report
    // `false` on the active one. `aria-current` marks the
    // current item of a NAVIGATION set and is not surfaced on a button by shipping
    // VoiceOver, which left the fill colour carrying the state on its own.
    for (const testId of ['graph-view-graph', 'graph-view-list']) {
      const input = segmentInput(testId);
      expect(input).not.toHaveAttribute('aria-pressed');
      expect(input).not.toHaveAttribute('aria-current');
    }
    const group = screen.getByTestId('graph-view-toggle');
    expect(group).toHaveAttribute('role', 'radiogroup');
    // Horizontal is not cosmetic: it is what tells a reader to expect Left/Right.
    expect(group).toHaveAttribute('aria-orientation', 'horizontal');
    // Two radios, so "1 of 2" is true.
    expect(within(group).getAllByRole('radio')).toHaveLength(2);
  });

  it('swaps the canvas for the table, and back', async () => {
    await mountAndSwitchToList();

    expect(screen.queryByTestId('graph-canvas')).not.toBeInTheDocument();
    expect(segmentInput('graph-view-list')).toBeChecked();

    await userEvent.click(screen.getByTestId('graph-view-graph'));

    expect(await screen.findByTestId('graph-canvas')).toBeInTheDocument();
    expect(screen.queryByTestId('graph-list')).not.toBeInTheDocument();
  });

  it('is the FIRST control reached by pressing Tab', async () => {
    // DRIVEN, not read off the DOM: enumerating `querySelectorAll` in document order
    // stays green if a positive `tabindex` or an `autoFocus` anywhere in the dialog
    // moves the real first stop. Tab from the dialog and see where focus lands.
    mountModal();
    await screen.findByTestId('graph-canvas');

    const dialog = screen.getByRole('dialog');
    (dialog as HTMLElement).focus();
    await userEvent.tab();

    expect(document.activeElement).toBe(segmentInput('graph-view-graph'));
  });

  it('is ONE tab stop, traversed with the arrow keys', async () => {
    // The behaviour a radiogroup buys, and the reason the second Tab assertion in
    // the test above had to go: two buttons were two stops, a radiogroup is one.
    // Tab reaches the group, Right moves within it, and a second Tab LEAVES it —
    // so a reader is not made to walk every option to get past the control.
    mountModal();
    await screen.findByTestId('graph-canvas');

    const dialog = screen.getByRole('dialog');
    (dialog as HTMLElement).focus();
    await userEvent.tab();
    expect(document.activeElement).toBe(segmentInput('graph-view-graph'));

    await userEvent.keyboard('{ArrowRight}');
    expect(document.activeElement).toBe(segmentInput('graph-view-list'));
    // Arrow selection is not focus-only: it commits, which is what makes the group
    // usable without a second keystroke.
    expect(segmentInput('graph-view-list')).toBeChecked();
    expect(await screen.findByTestId('graph-list')).toBeInTheDocument();

    await userEvent.tab();
    expect(document.activeElement).not.toBe(segmentInput('graph-view-graph'));
    expect(document.activeElement).not.toBe(segmentInput('graph-view-list'));
  });

  it('is still the first Tab stop while List is showing', async () => {
    await mountAndSwitchToList();

    const dialog = screen.getByRole('dialog');
    (dialog as HTMLElement).focus();
    await userEvent.tab();

    // The SELECTED radio is the group's tab stop, which is now List — that is the
    // roving-tabindex rule, not a regression in tab order.
    expect(document.activeElement).toBe(segmentInput('graph-view-list'));
  });

  it('resets to Graph when the modal closes — mode is a session setting', async () => {
    const { onClose } = await mountAndSwitchToList();

    await userEvent.click(screen.getByTestId('graph-modal-close'));

    expect(onClose).toHaveBeenCalledTimes(1);
    expect(segmentInput('graph-view-graph')).toBeChecked();
    expect(screen.getByTestId('graph-canvas')).toBeInTheDocument();
  });
});

describe('switching modes issues NO request', () => {
  it('renders the table from the same response the canvas drew', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    const before = graphCalls().length;
    expect(before).toBe(1);

    await userEvent.click(screen.getByTestId('graph-view-list'));
    await screen.findByTestId('graph-list');

    // Exact count, not `.some(...)`: the claim is that nothing was fetched.
    expect(graphCalls()).toHaveLength(before);
  });

  it('does not refetch on the way back to Graph either', async () => {
    await mountAndSwitchToList();
    const before = graphCalls().length;

    await userEvent.click(screen.getByTestId('graph-view-graph'));
    await screen.findByTestId('graph-canvas');

    expect(graphCalls()).toHaveLength(before);
  });
});

describe('every node and edge renders', () => {
  it('gives every node in the payload a row of its own', async () => {
    await mountAndSwitchToList();
    const payload = neighborhood();
    const table = screen.getByTestId('graph-list');

    // The whole invariant in one row: nothing the payload listed may be omitted.
    // Queried on an EXACT attribute, not a testid prefix — a prefix match would be
    // satisfied by a different node whose id merely starts the same way.
    for (const node of payload.nodes) {
      expect(
        table.querySelectorAll(`tbody tr[data-subject-id="${node.id}"]`).length
      ).toBeGreaterThan(0);
    }
  });

  it('renders exactly one row per edge, plus the focus and detached rows', async () => {
    await mountAndSwitchToList();
    const rows = screen.getByTestId('graph-list').querySelectorAll('tbody tr');
    // 5 edges + the focus head row + the one node no edge reaches.
    expect(rows).toHaveLength(7);
    expect(screen.getByTestId('graph-list-row-ent-focus')).toHaveAttribute(
      'data-row-kind',
      'focus'
    );
    expect(screen.getByTestId('graph-list-row-ent-orphan')).toHaveAttribute(
      'data-row-kind',
      'detached'
    );
  });

  it('gives a node that arrived on two edges two rows with distinct handles', async () => {
    await mountAndSwitchToList();
    const table = screen.getByTestId('graph-list');

    // Lisbon is reached from the studio AND from the asset. Handles keyed on the
    // subject alone would collide here and make `getByTestId` ambiguous.
    expect(table.querySelectorAll('tr[data-subject-id="ent-lisbon"]')).toHaveLength(2);
    expect(screen.getByTestId('graph-list-row-ent-lisbon-rel-3')).toBeInTheDocument();
    expect(screen.getByTestId('graph-list-row-ent-lisbon-rel-5')).toBeInTheDocument();
    expect(screen.getByTestId('graph-list-open-ent-lisbon-rel-3')).toBeInTheDocument();
    expect(screen.getByTestId('graph-list-open-ent-lisbon-rel-5')).toBeInTheDocument();
  });

  it('has no duplicate handle-keyed data-testid in the table', async () => {
    await mountAndSwitchToList();
    const ids = Array.from(screen.getByTestId('graph-list').querySelectorAll('[data-testid]')).map(
      (el) => el.getAttribute('data-testid')
    );
    // The identity chip's own testid repeats by design (one per row, scoped by
    // `within`); every handle-keyed id must be unique.
    const handleKeyed = ids.filter((id) => id !== null && !id.endsWith('-type'));
    const keyed = handleKeyed.filter((id) => id!.startsWith('graph-list-'));
    expect(new Set(keyed).size).toBe(keyed.length);
  });

  it('carries type, direction, name, edge label and range on one row', async () => {
    await mountAndSwitchToList();
    const row = screen.getByTestId('graph-list-row-ent-studio-rel-1');

    // name
    expect(within(row).getByTestId('graph-list-open-ent-studio-rel-1')).toHaveTextContent(
      'Estudio Tejo'
    );
    // type — the identity chip, resolved from the live catalog
    expect(within(row).getByTestId('graph-list-entity-type')).toHaveTextContent('Location');
    // direction — subject-relative: the shotAt edge ARRIVES at the studio
    expect(row.querySelector('[data-direction]')).toHaveAttribute('data-direction', 'incoming');
    expect(row).toHaveTextContent('VIEW_RENDERER.GRAPH_LIST_DIRECTION_INCOMING');
    // edge label
    expect(row).toHaveTextContent('shotAt');
    // range
    // Formatted through the relationship-table date grammar, not the raw wire value.
    expect(within(row).getByTestId('graph-list-range-ent-studio-rel-1')).toHaveTextContent(
      'VIEW_RENDERER.GRAPH_LIST_RANGE_BOTH:Mar 4, 2024,Jul 19, 2024'
    );
    // and the end it hangs off, without which a hop-2 row is unreadable
    expect(row).toHaveTextContent('Ana Duarte');
    expect(row).toHaveAttribute('data-hop', '1');
  });

  it('names the node a hop-2 row hangs off, not the focus', async () => {
    await mountAndSwitchToList();
    const row = screen.getByTestId('graph-list-row-ent-lisbon-rel-3');
    expect(row).toHaveAttribute('data-hop', '2');
    expect(row).toHaveTextContent('Estudio Tejo');
    expect(row).not.toHaveTextContent('Ana Duarte');
  });

  it('localizes an open-ended range instead of punctuating it', async () => {
    await mountAndSwitchToList();
    // A lone date under a "Range" header could be either bound, and a trailing
    // dash does not translate.
    expect(screen.getByTestId('graph-list-range-ent-lisbon-rel-3')).toHaveTextContent(
      'VIEW_RENDERER.GRAPH_LIST_RANGE_FROM:Jan 1, 2019'
    );
    expect(screen.getByTestId('graph-list-range-ent-ghost-rel-4')).toHaveTextContent(
      'VIEW_RENDERER.GRAPH_LIST_RANGE_UNTIL:May 5, 2021'
    );
  });

  it('carries the withheld-edge count the canvas draws as a +N chip', async () => {
    await mountAndSwitchToList();

    // Without this the ACCESSIBLE rendering would silently carry less than the
    // visual one, for the reader who cannot see the chip.
    const focusMark = screen.getByTestId('graph-list-withheld-ent-focus');
    expect(focusMark).toHaveAttribute('data-withheld', '12');
    expect(focusMark).toHaveTextContent('+12');
    expect(focusMark).toHaveTextContent('VIEW_RENDERER.GRAPH_LIST_WITHHELD:12');

    expect(screen.getByTestId('graph-list-withheld-ent-studio-rel-1')).toHaveAttribute(
      'data-withheld',
      '3'
    );
    // A node with nothing withheld gets no marker at all.
    expect(screen.queryByTestId('graph-list-withheld-asset-1-rel-2')).not.toBeInTheDocument();
  });

  it('states a node’s withheld count ONCE even when it has two rows', async () => {
    await mountAndSwitchToList();
    const table = screen.getByTestId('graph-list');

    // `undisplayedEdgeCount` is per NODE and the canvas draws one chip per node.
    // Lisbon has 4 withheld and two rows; reporting it on both reads as eight.
    const lisbonRows = Array.from(table.querySelectorAll('tr[data-subject-id="ent-lisbon"]'));
    expect(lisbonRows).toHaveLength(2);
    const marked = lisbonRows.filter((row) => row.querySelector('[data-withheld]') !== null);
    expect(marked).toHaveLength(1);
    expect(marked[0]!.querySelector('[data-withheld]')).toHaveAttribute('data-withheld', '4');
  });

  it('retains a TOMBSTONE row and marks it, but never links it', async () => {
    await mountAndSwitchToList();
    const row = screen.getByTestId('graph-list-row-ent-ghost-rel-4');

    // The entity route renders a not-found screen for a deleted entity, so a live
    // control here lands the reader on a 404. Retained and marked, never a link —
    // the same rule the breadcrumb crumb and the asset row follow.
    expect(row).toHaveTextContent('Deleted Studio');
    expect(within(row).queryByTestId('graph-list-open-ent-ghost-rel-4')).not.toBeInTheDocument();
    expect(within(row).queryByRole('button')).toBeNull();
  });

  it('marks a tombstone in TEXT, not only in CSS and a data attribute', async () => {
    await mountAndSwitchToList();
    const row = screen.getByTestId('graph-list-row-ent-ghost-rel-4');

    // `italic opacity-70` is invisible to a screen reader and `data-tombstone` is
    // invisible to everything, so a gate that asserts only those two stays green
    // when the marking is deleted outright — which is exactly what happened.
    expect(row).toHaveTextContent('VIEW_RENDERER.GRAPH_TOMBSTONE_ANNOUNCEMENT');
    expect(within(row).getByTestId('graph-list-name-ent-ghost-rel-4')).toHaveAttribute(
      'data-tombstone',
      'true'
    );
  });

  it('marks an ASSET row with its media type, not an entity-type chip', async () => {
    await mountAndSwitchToList();
    const row = screen.getByTestId('graph-list-row-asset-1-rel-2');

    // `image` is a media type. Putting it through the identity chip would present
    // it as a type the tenant had modelled.
    // Humanized, never the raw slug — a slug in a label leaks an internal
    // identifier, and this is also what the canvas prints beneath an asset node.
    expect(within(row).getByTestId('graph-list-asset-type')).toHaveTextContent('Image');
    expect(within(row).getByTestId('graph-list-asset-type')).toHaveTextContent(
      'VIEW_RENDERER.GRAPH_LIST_ASSET_KIND'
    );
    expect(within(row).queryByTestId('graph-list-entity-type')).not.toBeInTheDocument();
    // Subject-relative direction: the asset MENTIONS the person.
    expect(row.querySelector('[data-direction]')).toHaveAttribute('data-direction', 'outgoing');
  });

  it('gives the focus row no link and no relationship cells', async () => {
    await mountAndSwitchToList();
    const row = screen.getByTestId('graph-list-row-ent-focus');

    expect(within(row).getByTestId('graph-list-focus-name')).toHaveTextContent('Ana Duarte');
    // Linking to the page the reader is already on is the dead affordance this
    // epic has refused throughout.
    expect(within(row).queryByRole('button')).toBeNull();
    expect(row).toHaveAttribute('data-hop', '0');
    expect(row).toHaveTextContent('VIEW_RENDERER.GRAPH_LIST_FOCUS');
  });
});

describe('rows navigate like nodes', () => {
  it('opens an entity row’s resolved view and closes the modal', async () => {
    const { onClose } = await mountAndSwitchToList();

    await userEvent.click(screen.getByTestId('graph-list-open-ent-studio-rel-1'));

    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/metadata/entities/$entityId',
      params: { entityId: 'ent-studio' },
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('deep-links an asset row to asset detail instead', async () => {
    await mountAndSwitchToList();

    await userEvent.click(screen.getByTestId('graph-list-open-asset-1-rel-2'));

    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/assets/$assetId',
      params: { assetId: 'asset-1' },
    });
  });

  it('is keyboard reachable and Enter-activatable', async () => {
    await mountAndSwitchToList();

    const control = screen.getByTestId('graph-list-open-ent-lisbon-rel-3');
    control.focus();
    expect(control).toHaveFocus();
    await userEvent.keyboard('{Enter}');

    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/metadata/entities/$entityId',
      params: { entityId: 'ent-lisbon' },
    });
  });

  it('is a real table: a caption, column scopes, and a row header per row', async () => {
    await mountAndSwitchToList();
    const table = screen.getByTestId('graph-list');

    expect(table.querySelector('caption')).toHaveTextContent('VIEW_RENDERER.GRAPH_LIST_CAPTION');
    const headers = Array.from(table.querySelectorAll('thead th'));
    expect(headers).toHaveLength(7);
    for (const header of headers) expect(header).toHaveAttribute('scope', 'col');
    // `scope="row"` is what makes each cell announce against the thing it describes.
    const rowHeaders = table.querySelectorAll('tbody th[scope="row"]');
    expect(rowHeaders).toHaveLength(7);
  });
});

describe('session state survives the toggle', () => {
  it('preserves depth and filters across List and back', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');

    await userEvent.click(screen.getByTestId('graph-depth-3'));
    await userEvent.click(screen.getByTestId('graph-filter-shotAt'));
    await waitFor(() => {
      const calls = graphCalls();
      expect(calls[calls.length - 1]).toContain('relationshipTypes=shotAt');
    });
    const afterSettings = graphCalls().length;

    await userEvent.click(screen.getByTestId('graph-view-list'));
    await screen.findByTestId('graph-list');
    await userEvent.click(screen.getByTestId('graph-view-graph'));
    await screen.findByTestId('graph-canvas');

    expect(segmentInput('graph-depth-3')).toBeChecked();
    expect(screen.getByTestId('graph-filter-shotAt')).toHaveAttribute('aria-pressed', 'true');
    // Preserved STATE, not a re-derived one: a round trip that refetched would
    // have grown this count even if the controls looked right.
    expect(graphCalls()).toHaveLength(afterSettings);
  });

  it('keeps the list on the filtered neighborhood the chips describe', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');

    const narrowed = neighborhood();
    narrowed.edges = [narrowed.edges[0]!];
    narrowed.nodes = narrowed.nodes.filter((n) => n.id === ENTITY_ID || n.id === 'ent-studio');
    mockGet.mockImplementation((url: string) =>
      Promise.resolve(url.includes('entities/types') ? TYPE_CATALOG : { data: narrowed })
    );

    await userEvent.click(screen.getByTestId('graph-filter-shotAt'));
    await userEvent.click(screen.getByTestId('graph-view-list'));

    const table = await screen.findByTestId('graph-list');
    await waitFor(() => expect(table.querySelectorAll('tbody tr')).toHaveLength(2));
    expect(screen.queryByTestId('graph-list-row-ent-lisbon-rel-3')).not.toBeInTheDocument();
  });
});

describe('the modal’s icon controls survive the primitive’s non-merged classes', () => {
  it('sets padding INLINE on the control a class cannot size', async () => {
    // Found on the deployment, not in jsdom: `Button` composes with `clsx`, not
    // `tailwind-merge`, so a caller's `p-0` sits BESIDE the size variant's
    // `px-3 py-1.5` and loses on stylesheet order. The close button measured 28px
    // wide with 12px of horizontal padding, squeezing its 14px glyph to **2px** —
    // an invisible close affordance. jsdom resolves no layout, so the only
    // assertable artefact is the inline style it stores, which is exactly why the
    // fix is an inline style.
    //
    // The depth cells left this list when they became segments: `SegmentedGroup`
    // sets its own padding and takes no `size` variant, so there is no competing
    // class for a caller's to lose to and no inline override to assert.
    mountModal();
    await screen.findByTestId('graph-canvas');

    expect(screen.getByTestId('graph-modal-close')).toHaveStyle({ padding: '0px' });
    // And no dead `p-0`/`px-*` class left claiming to do the job.
    expect(screen.getByTestId('graph-modal-close').className).not.toMatch(/\bp-0\b/);
  });

  it('gives the chip controls their intended inline inset', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    // `graph-filter-all` is still a `Button` — see the FilterBar comment for why the
    // cleared state of a multi-select group is not a radio and did not migrate.
    expect(screen.getByTestId('graph-filter-all')).toHaveStyle({ paddingInline: '10px' });
    expect(screen.getByTestId('graph-filter-all').className).not.toMatch(/\bpx-2\.5\b/);
  });
});

describe('the canvas is readable too, not just focusable', () => {
  it('does not prune its own subtree, so every node stop has a name', async () => {
    // `role="img"` maps to a LEAF and user agents prune its descendants, while
    // `tabIndex` survives — so the canvas was one UNNAMED tab stop per node, and
    // Graph is the default mode, so that is what a screen-reader user met first.
    mountModal();
    const canvas = await screen.findByTestId('graph-canvas');

    expect(canvas).not.toHaveAttribute('role', 'img');
    expect(canvas).toHaveAttribute('role', 'group');

    const stops = Array.from(
      canvas.querySelectorAll<SVGGElement>('[tabindex]:not([tabindex="-1"])')
    );
    expect(stops.length).toBeGreaterThan(0);
    for (const stop of stops) {
      expect(stop.getAttribute('aria-label')).toBeTruthy();
    }
  });

  it('names a tombstone node as deleted rather than leaving it a bare title', async () => {
    const withTombstone = neighborhood();
    withTombstone.nodes = withTombstone.nodes.map((node) =>
      node.id === 'ent-studio' ? { ...node, tombstone: true } : node
    );
    mockGet.mockImplementation((url: string) =>
      Promise.resolve(url.includes('entities/types') ? TYPE_CATALOG : { data: withTombstone })
    );
    mountModal();
    await screen.findByTestId('graph-canvas');

    const node = screen.getByTestId('graph-node-ent-studio');
    // With no role at all, `aria-label` on a generic <g> is ignored and the inner
    // <text> would be read as a live title.
    expect(node).toHaveAttribute('role', 'img');
    expect(node.getAttribute('aria-label')).toContain('VIEW_RENDERER.GRAPH_TOMBSTONE_ANNOUNCEMENT');
    expect(node.getAttribute('tabindex')).toBeNull();
  });

  it('hides edge strokes from the a11y tree, since the list carries their meaning', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    expect(screen.getByTestId('graph-edge-rel-1')).toHaveAttribute('aria-hidden', 'true');
  });
});

describe('the mode change is perceivable', () => {
  it('names the swapped region, and announces the swap through the live region', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');

    const region = screen.getByTestId('graph-modal-body');
    expect(region.getAttribute('id')).toBeTruthy();
    expect(region).toHaveAttribute('role', 'region');
    expect(region.getAttribute('aria-label')).toBeTruthy();
    // Focusable, because the region scrolls and the focus/tombstone rows have no
    // control of their own — an all-tombstone list would otherwise have no way in.
    expect(region).toHaveAttribute('tabindex', '0');

    // NOT `aria-controls`. That existed because buttons with `aria-current` said
    // nothing about the swap; a radiogroup announces its own selection, and
    // `aria-controls` is neither part of that pattern nor surfaced by shipping AT.
    // What carries the swap is the live region, asserted in full by
    // "announces which rendering is showing" below — pinned here as the
    // REPLACEMENT for the removed relationship so the two cannot both disappear.
    expect(screen.getByTestId('graph-mode-status')).toHaveAttribute('role', 'status');
  });

  it('announces which rendering is showing', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    const status = screen.getByTestId('graph-mode-status');
    expect(status).toHaveAttribute('role', 'status');
    expect(status).toHaveTextContent('VIEW_RENDERER.GRAPH_RENDERING_GRAPH');

    await userEvent.click(screen.getByTestId('graph-view-list'));

    expect(await screen.findByTestId('graph-list')).toBeInTheDocument();
    expect(screen.getByTestId('graph-mode-status')).toHaveTextContent(
      'VIEW_RENDERER.GRAPH_RENDERING_LIST'
    );
  });

  it('conveys the active segment without relying on fill colour', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    // What this replaced: `aria-current` plus an `sr-only` "selected" word. The word
    // existed because `aria-current` is a navigation-set marker that shipping
    // VoiceOver does not surface on a button, leaving the variant colour carrying the
    // state alone. A radio carries its own state, so the word is gone and the state
    // is asserted where a reader actually gets it — the control's checked-ness — not
    // as text a radio would then announce twice.
    expect(segmentInput('graph-view-graph')).toBeChecked();
    expect(segmentInput('graph-view-list')).not.toBeChecked();
    expect(screen.getByTestId('graph-view-toggle')).not.toHaveTextContent(
      'VIEW_RENDERER.GRAPH_VIEW_SELECTED'
    );
  });
});

describe('the footer legend follows the mode', () => {
  it('drops the canvas-only legend lines in List mode', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    const footer = screen.getByTestId('graph-footer');
    expect(footer).toHaveTextContent('VIEW_RENDERER.GRAPH_LEGEND_TIME_ANCHORED');
    expect(footer).toHaveTextContent('VIEW_RENDERER.GRAPH_LEGEND_CLICK');

    await userEvent.click(screen.getByTestId('graph-view-list'));
    await screen.findByTestId('graph-list');

    // There are no dashed strokes and no nodes to click in a table — and two row
    // kinds deliberately have no control at all.
    expect(screen.getByTestId('graph-footer')).not.toHaveTextContent(
      'VIEW_RENDERER.GRAPH_LEGEND_TIME_ANCHORED'
    );
    expect(screen.getByTestId('graph-footer')).not.toHaveTextContent(
      'VIEW_RENDERER.GRAPH_LEGEND_CLICK'
    );
    expect(screen.getByTestId('graph-footer')).toHaveTextContent(
      'VIEW_RENDERER.GRAPH_LEGEND_ROW_CLICK'
    );
    // The +N line survives, because the list carries the same count.
    expect(screen.getByTestId('graph-footer')).toHaveTextContent(
      'VIEW_RENDERER.GRAPH_LEGEND_TRUNCATION'
    );
  });
});

describe('a filter that survives nothing', () => {
  /** The server walks FROM the focus, so a focus-incident-free filter ships focus only. */
  function focusOnly(): EntityGraph {
    const base = neighborhood();
    return {
      ...base,
      nodes: base.nodes.filter((node) => node.id === ENTITY_ID),
      edges: [],
      truncation: { nodes: { loaded: 1, total: 214, cap: 500, truncated: true }, edgePageSize: 25 },
    };
  }

  it('says the FILTER is why, and offers the way back', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    mockGet.mockImplementation((url: string) =>
      Promise.resolve(url.includes('entities/types') ? TYPE_CATALOG : { data: focusOnly() })
    );

    // `partOf` never touches the focus, and the chip vocabulary comes from the
    // UNFILTERED response, so this is reachable straight from the UI.
    await userEvent.click(screen.getByTestId('graph-filter-partOf'));

    const empty = await screen.findByTestId('graph-filtered-empty');
    expect(empty).toHaveTextContent('VIEW_RENDERER.GRAPH_FILTERED_EMPTY');
    // Never the unfiltered copy, which would blame the entity for the filter.
    expect(screen.queryByTestId('graph-empty')).not.toBeInTheDocument();

    mockGet.mockImplementation((url: string) =>
      Promise.resolve(url.includes('entities/types') ? TYPE_CATALOG : { data: neighborhood() })
    );
    await userEvent.click(screen.getByText('VIEW_RENDERER.GRAPH_FILTER_CLEAR'));

    expect(await screen.findByTestId('graph-canvas')).toBeInTheDocument();
    expect(screen.getByTestId('graph-filter-all')).toHaveAttribute('aria-current', 'true');
  });

  it('never renders a one-row table of blanks in List mode', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    await userEvent.click(screen.getByTestId('graph-view-list'));
    await screen.findByTestId('graph-list');
    mockGet.mockImplementation((url: string) =>
      Promise.resolve(url.includes('entities/types') ? TYPE_CATALOG : { data: focusOnly() })
    );

    await userEvent.click(screen.getByTestId('graph-filter-partOf'));

    // The old gate (`positioned.length === 0`) let a focus-only response through as
    // a lone row of em-dashes under a caption promising every node and relationship.
    expect(await screen.findByTestId('graph-filtered-empty')).toBeInTheDocument();
    expect(screen.queryByTestId('graph-list')).not.toBeInTheDocument();
  });

  it('still uses the designed empty state when nothing is filtered', async () => {
    mockGet.mockImplementation((url: string) =>
      Promise.resolve(url.includes('entities/types') ? TYPE_CATALOG : { data: focusOnly() })
    );
    mountModal();

    expect(await screen.findByTestId('graph-empty')).toBeInTheDocument();
    expect(screen.queryByTestId('graph-filtered-empty')).not.toBeInTheDocument();
  });
});

describe('the range cell uses the relationship-table date grammar', () => {
  it('formats a date-only bound instead of printing the stored string', async () => {
    await mountAndSwitchToList();
    // `formatDate('2024-03-04')` parses midnight UTC and formats locally, so the raw
    // value renders a day early west of Greenwich — a bug this epic has shipped.
    // `vitest.config.ts` pins TZ=America/New_York so this is provable anywhere.
    const cell = screen.getByTestId('graph-list-range-ent-studio-rel-1');
    expect(cell).not.toHaveTextContent('2024-03-04');
    expect(cell).toHaveTextContent('Mar 4, 2024');
    expect(cell).toHaveTextContent('Jul 19, 2024');
  });

  it('renders a bare YEAR verbatim rather than shifting it', async () => {
    const graph = neighborhood();
    graph.edges = graph.edges.map((edge) =>
      edge.id === 'rel-3' ? { ...edge, startDate: '2019', endDate: '2021' } : edge
    );
    mockGet.mockImplementation((url: string) =>
      Promise.resolve(url.includes('entities/types') ? TYPE_CATALOG : { data: graph })
    );
    await mountAndSwitchToList();

    const cell = screen.getByTestId('graph-list-range-ent-lisbon-rel-3');
    expect(cell).toHaveTextContent('2019');
    expect(cell).toHaveTextContent('2021');
    expect(cell).not.toHaveTextContent('2018');
    expect(cell).not.toHaveTextContent('2020');
  });
});

describe('the caption tells the truth about truncation', () => {
  it('reports loaded/total instead of promising everything when truncated', async () => {
    await mountAndSwitchToList();
    // The honest numbers are in the footer, OUTSIDE the table, so a reader who
    // navigates by caption would never meet them.
    expect(screen.getByTestId('graph-list-caption')).toHaveTextContent(
      'VIEW_RENDERER.GRAPH_LIST_CAPTION_TRUNCATED:6,214'
    );
  });

  it('promises everything only when the server did not truncate', async () => {
    const whole = neighborhood();
    whole.truncation = {
      nodes: { loaded: 6, total: 6, cap: 500, truncated: false },
      edgePageSize: 25,
    };
    mockGet.mockImplementation((url: string) =>
      Promise.resolve(url.includes('entities/types') ? TYPE_CATALOG : { data: whole })
    );
    await mountAndSwitchToList();

    expect(screen.getByTestId('graph-list-caption')).toHaveTextContent(
      'VIEW_RENDERER.GRAPH_LIST_CAPTION'
    );
    expect(screen.getByTestId('graph-list-caption')).not.toHaveTextContent('CAPTION_TRUNCATED');
  });
});

describe('the shared honest states (Rule: one answer per question)', () => {
  it('shows the designed empty state in List mode too', async () => {
    mockGet.mockImplementation((url: string) =>
      Promise.resolve(
        url.includes('entities/types')
          ? TYPE_CATALOG
          : {
              data: {
                focus: { entityId: ENTITY_ID, subtype: 'person', title: 'Ana', present: false },
                nodes: [],
                edges: [],
                truncation: {
                  nodes: { loaded: 0, total: 0, cap: 500, truncated: false },
                  edgePageSize: 25,
                },
              } satisfies EntityGraph,
            }
      )
    );
    mountModal();
    await screen.findByTestId('graph-empty');

    await userEvent.click(screen.getByTestId('graph-view-list'));

    // Both modes answer "is this neighborhood empty" identically, because the
    // gates live above the branch.
    expect(screen.getByTestId('graph-empty')).toBeInTheDocument();
    expect(screen.queryByTestId('graph-list')).not.toBeInTheDocument();
  });

  it('shows the modal-scoped error in List mode too', async () => {
    mockGet.mockImplementation((url: string) =>
      url.includes('entities/types')
        ? Promise.resolve(TYPE_CATALOG)
        : Promise.reject(new Error('neptune unavailable'))
    );
    mountModal();
    await screen.findByTestId('graph-error');

    await userEvent.click(screen.getByTestId('graph-view-list'));

    expect(screen.getByTestId('graph-error')).toBeInTheDocument();
    expect(screen.queryByTestId('graph-list')).not.toBeInTheDocument();
  });
});

// The pure model

describe('buildGraphList', () => {
  it('covers every node exactly once as some row’s subject', () => {
    const graph = neighborhood();
    const rows = buildGraphList(graph, FOCUS_ID);
    const subjects = rows.map((row) => row.subject.id);

    for (const node of graph.nodes) expect(subjects).toContain(node.id);
    // No node is introduced twice as a bare node row: the extra appearances are
    // edge rows, one per edge.
    expect(rows.filter((row) => row.edge === null)).toHaveLength(2); // focus + orphan
    expect(rows.filter((row) => row.edge !== null)).toHaveLength(graph.edges.length);
    // Every edge exactly once, so the "every edge" half is total too.
    expect(new Set(rows.map((row) => row.edge?.id).filter(Boolean)).size).toBe(graph.edges.length);
  });

  it('makes the FARTHER end the subject and the nearer end the anchor', () => {
    const rows = buildGraphList(neighborhood(), FOCUS_ID);
    const hop2 = rows.find((row) => row.edge?.id === 'rel-3')!;
    expect(hop2.subject.id).toBe('ent-lisbon');
    expect(hop2.anchor?.id).toBe('ent-studio');
    expect(hop2.hop).toBe(2);
  });

  it('labels direction relative to the SUBJECT', () => {
    const rows = buildGraphList(neighborhood(), FOCUS_ID);
    // focus --shotAt--> studio: the edge arrives AT the studio, which is the row.
    expect(rows.find((r) => r.edge?.id === 'rel-1')!.direction).toBe('incoming');
    // asset --mentions--> focus: the asset is the row and it points outward.
    expect(rows.find((r) => r.edge?.id === 'rel-2')!.direction).toBe('outgoing');
  });

  it('falls back to the edge’s own orientation for two nodes at the same hop', () => {
    const graph = neighborhood();
    graph.edges = [
      ...graph.edges,
      {
        id: 'rel-sibling',
        source: 'asset-1',
        target: 'ent-studio',
        relationshipType: 'depicts',
        startDate: null,
        endDate: null,
      },
    ];
    const row = buildGraphList(graph, FOCUS_ID).find((r) => r.edge?.id === 'rel-sibling')!;
    // Both are hop 1, so the row reads source → target.
    expect(row.anchor?.id).toBe('asset-1');
    expect(row.subject.id).toBe('ent-studio');
    expect(row.direction).toBe('incoming');
  });

  it('puts the focus first and orders the rest by hop, then title, then edge', () => {
    const rows = buildGraphList(neighborhood(), FOCUS_ID);
    expect(rows.map((row) => `${row.subject.id}/${row.edge?.id ?? '-'}`)).toEqual([
      `${ENTITY_ID}/-`, // the head row
      'ent-ghost/rel-4', // hop 1, "deleted studio"
      'ent-studio/rel-1', // hop 1, "estudio tejo"
      'asset-1/rel-2', // hop 1, "portrait.jpg"
      'ent-lisbon/rel-5', // hop 2, "documents" sorts before "partOf"
      'ent-lisbon/rel-3', // hop 2, the same node's second arrival
      'ent-orphan/-', // unreachable, last
    ]);
  });

  it('orders two identical relationships by edge id, not by payload order', () => {
    // The last tie-break is what makes the table independent of the SERVER's edge
    // order, which no contract pins (it is an openCypher result set). A stable
    // sort alone would inherit that order, so this row is the only one that can
    // discriminate the tie-break — payload order here is the reverse of id order.
    const graph = neighborhood();
    graph.edges = [
      ...graph.edges,
      {
        id: 'rel-9',
        source: 'ent-studio',
        target: 'ent-lisbon',
        relationshipType: 'partOf',
        startDate: null,
        endDate: null,
      },
      {
        id: 'rel-6',
        source: 'ent-studio',
        target: 'ent-lisbon',
        relationshipType: 'partOf',
        startDate: null,
        endDate: null,
      },
    ];
    const partOf = buildGraphList(graph, FOCUS_ID)
      .filter((row) => row.edge?.relationshipType === 'partOf')
      .map((row) => row.edge!.id);
    expect(partOf).toEqual(['rel-3', 'rel-6', 'rel-9']);
  });

  it('is deterministic — the same payload builds the same table twice', () => {
    const a = buildGraphList(neighborhood(), FOCUS_ID).map((row) => row.key);
    const b = buildGraphList(neighborhood(), FOCUS_ID).map((row) => row.key);
    expect(a).toEqual(b);
  });

  it('reports an unreachable node’s hop as null rather than guessing', () => {
    const row = buildGraphList(neighborhood(), FOCUS_ID).find(
      (r) => r.subject.id === 'ent-orphan'
    )!;
    expect(row.kind).toBe('detached');
    expect(row.hop).toBeNull();
    expect(row.edge).toBeNull();
    expect(row.anchor).toBeNull();
  });

  it('sorts two unreachable rows stably instead of returning NaN', () => {
    // `Infinity - Infinity` is NaN, and a comparator that returns NaN reorders
    // identical data between renders.
    const graph = neighborhood();
    graph.nodes = [
      ...graph.nodes,
      {
        id: 'ent-orphan-2',
        kind: 'entity',
        subtype: 'organization',
        title: 'Another Orphan',
        tombstone: false,
        undisplayedEdgeCount: 0,
      },
    ];
    const once = buildGraphList(graph, FOCUS_ID).map((r) => r.subject.id);
    const twice = buildGraphList(graph, FOCUS_ID).map((r) => r.subject.id);
    expect(once).toEqual(twice);
    expect(once.slice(-2)).toEqual(['ent-orphan-2', 'ent-orphan']);
    expect(twice.slice(-2)).toEqual(['ent-orphan-2', 'ent-orphan']);
  });

  it('drops an edge whose endpoint the payload did not ship, keeping the node rows', () => {
    const graph = neighborhood();
    graph.edges = [
      ...graph.edges,
      {
        id: 'rel-dangling',
        source: ENTITY_ID,
        target: 'ent-absent',
        relationshipType: 'ghost',
        startDate: null,
        endDate: null,
      },
    ];
    const rows = buildGraphList(graph, FOCUS_ID);
    expect(rows.find((r) => r.edge?.id === 'rel-dangling')).toBeUndefined();
    expect(rows).toHaveLength(7);
  });

  it('returns nothing for an absent or empty neighborhood', () => {
    expect(buildGraphList(undefined, FOCUS_ID)).toEqual([]);
    expect(buildGraphList(neighborhood({ nodes: [] }), FOCUS_ID)).toEqual([]);
  });

  it('omits the head row when the focus is not among the nodes', () => {
    // The focus is an ARGUMENT now, so "absent" is stated by naming an id the payload
    // does not carry — rather than by editing a `focus` block the builder no longer reads.
    const graph = neighborhood();
    const rows = buildGraphList(graph, 'ent-missing');
    expect(rows.some((row) => row.kind === 'focus')).toBe(false);
    // Still nothing omitted: every listed node has a row.
    for (const node of graph.nodes) {
      expect(rows.map((r) => r.subject.id)).toContain(node.id);
    }
  });
});

describe('edgeRange', () => {
  const base = {
    id: 'e',
    source: 'a',
    target: 'b',
    relationshipType: 'x',
    startDate: null,
    endDate: null,
  };

  it('classifies the four shapes', () => {
    expect(edgeRange(null)).toEqual({ kind: 'none' });
    expect(edgeRange(base)).toEqual({ kind: 'none' });
    expect(edgeRange({ ...base, startDate: '2024-01-01', endDate: '2024-06-01' })).toEqual({
      kind: 'both',
      start: '2024-01-01',
      end: '2024-06-01',
    });
    expect(edgeRange({ ...base, startDate: '2024-01-01' })).toEqual({
      kind: 'from',
      start: '2024-01-01',
    });
    expect(edgeRange({ ...base, endDate: '2024-06-01' })).toEqual({
      kind: 'until',
      end: '2024-06-01',
    });
  });
});
