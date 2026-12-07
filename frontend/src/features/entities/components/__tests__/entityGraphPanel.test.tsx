/**
 * The inline graph panel: what it reads, and how deep.
 *
 * The query is exercised for REAL (mocked at `@/shared/api`, not at the hook), because
 * the claims worth testing here are about the WIRE — that a panel visible on load reads
 * two hops and not five, that a depth cell is a new read at that depth, and that
 * collapsing stops every read the section makes. A mocked hook cannot show any of them.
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

import { EntityGraphPanel } from '../EntityGraphPanel';
import type { EntityGraph } from '../../api/graph';

const ENTITY_ID = 'ent-focus';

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
        undisplayedEdgeCount: 0,
      },
      {
        id: 'ent-studio',
        kind: 'entity',
        subtype: 'location',
        title: 'Estudio Tejo',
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
        startDate: null,
        endDate: null,
      },
    ],
    truncation: { nodes: { loaded: 2, total: 2, cap: 500, truncated: false }, edgePageSize: 25 },
    ...overrides,
  };
}

/**
 * The same neighbourhood plus an asset node, so both filter axes have more than one option.
 *
 * The base fixture deliberately has one kind and one relationship type — which is exactly
 * the case where the bar must render NOTHING.
 */
function mixedNeighborhood(): EntityGraph {
  const base = neighborhood();
  return {
    ...base,
    nodes: [
      ...base.nodes,
      {
        id: 'asset-1',
        kind: 'asset',
        subtype: 'video',
        title: 'take.mp4',
        tombstone: false,
        undisplayedEdgeCount: 0,
      },
    ],
    edges: [
      ...base.edges,
      {
        id: 'rel-2',
        source: 'asset-1',
        target: ENTITY_ID,
        relationshipType: 'mentions',
        startDate: null,
        endDate: null,
      },
    ],
  };
}

function mountPanel() {
  /*
    `gcTime` is the app's default rather than 0, because one test below is ABOUT the
    cache: at `gcTime: 0` an entry is collected the instant it goes unused, so stepping
    back to an earlier depth would re-read no matter what the hook does, and the test
    would be measuring the test client.
  */
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 5 * 60 * 1000 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <EntityGraphPanel entityId={ENTITY_ID} />
    </QueryClientProvider>
  );
}

/** The radio behind a depth cell — the checked state lives on the input, not the label. */
function depthInput(cell: number): HTMLInputElement {
  return within(screen.getByTestId(`graph-panel-depth-${cell}`)).getByRole(
    'radio'
  ) as HTMLInputElement;
}

/** Presses the disclosure. The panel opens SHOWN, so the first press collapses it. */
const toggle = () => userEvent.click(screen.getByTestId('entity-graph-panel-toggle'));

beforeEach(() => {
  mockGet.mockReset();
  mockNavigate.mockReset();
  mockGet.mockResolvedValue({ data: neighborhood() });
});

describe('shown on load', () => {
  it('reads two hops and draws them, with no press required', async () => {
    mountPanel();
    await screen.findByTestId('graph-canvas');

    expect(mockGet).toHaveBeenCalledWith(expect.stringContaining('depth=2'));
    expect(depthInput(2)).toBeChecked();
    expect(screen.getByTestId(`graph-node-${ENTITY_ID}`)).toBeInTheDocument();
    expect(screen.getByTestId('graph-node-ent-studio')).toBeInTheDocument();
  });

  it('never reads deeper than two on its own', async () => {
    mountPanel();
    await screen.findByTestId('graph-canvas');

    // The read is kept small by DEPTH, which is the whole reason the panel can be
    // visible on load. A page that opened at 3 would have chosen the cost for the reader.
    for (const deeper of ['depth=3', 'depth=4', 'depth=5']) {
      expect(mockGet).not.toHaveBeenCalledWith(expect.stringContaining(deeper));
    }
  });

  it('announces its expanded state and offers every depth from 1 to 5', async () => {
    mountPanel();
    await screen.findByTestId('graph-canvas');

    expect(screen.getByTestId('entity-graph-panel-toggle')).toHaveAttribute(
      'aria-expanded',
      'true'
    );
    for (const cell of [1, 2, 3, 4, 5]) {
      expect(screen.getByTestId(`graph-panel-depth-${cell}`)).toBeInTheDocument();
    }
  });

  it('puts the disclosure inside a heading, so the section is in the outline', () => {
    mountPanel();
    // A screen-reader user navigates this page by heading; a bare button would make the
    // panel invisible to that pass.
    const heading = screen.getByRole('heading', { level: 2 });
    expect(within(heading).getByTestId('entity-graph-panel-toggle')).toBeInTheDocument();
  });
});

describe('collapsing puts it away completely', () => {
  it('stops every read this section makes', async () => {
    mountPanel();
    await screen.findByTestId('graph-canvas');
    mockGet.mockClear();

    await toggle(); // now a collapse
    await waitFor(() => expect(screen.getByTestId('entity-graph-panel-hint')).toBeInTheDocument());
    // Including `entities/types`, which the type-catalog resolver would otherwise keep
    // asking for from the shell — the reason the read-bearing hooks live in the child.
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('says the graph is HIDDEN, not that there is nothing to show', async () => {
    mountPanel();
    await screen.findByTestId('graph-canvas');
    await toggle();

    // An entity with no neighbourhood has its own, different message on the canvas;
    // these two states must not read the same.
    expect(screen.getByTestId('entity-graph-panel-hint')).toHaveTextContent(
      'VIEW_RENDERER.GRAPH_PANEL_HINT'
    );
    expect(screen.queryByTestId('graph-empty')).not.toBeInTheDocument();
  });

  it('removes the canvas and its controls rather than hiding them', async () => {
    mountPanel();
    await screen.findByTestId('graph-canvas');
    await toggle();

    expect(screen.queryByTestId('graph-canvas')).not.toBeInTheDocument();
    expect(screen.queryByTestId('graph-panel-depth-control')).not.toBeInTheDocument();
    expect(screen.queryByTestId('graph-panel-view-toggle')).not.toBeInTheDocument();
  });

  it('leaves exactly ONE tab stop — the disclosure itself', async () => {
    /*
      The reason the body is gated on RENDER rather than on visibility. A collapsed
      disclosure that keeps its children behind `max-height: 0` leaves every node button
      in the tab order, so a keyboard reader tabs into an invisible canvas. Counting the
      focusables is the only assertion that would catch that regression: the canvas is
      not VISIBLE either way, so `queryByTestId` alone would still pass.
    */
    const { container } = mountPanel();
    await screen.findByTestId('graph-canvas');
    await toggle();

    const focusable = container.querySelectorAll(
      'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
    );
    expect(focusable).toHaveLength(1);
    expect(focusable[0]).toHaveAttribute('data-testid', 'entity-graph-panel-toggle');
  });

  it('re-opens without re-walking the graph, because the depth is still cached', async () => {
    mountPanel();
    await screen.findByTestId('graph-canvas');
    await toggle();
    mockGet.mockClear();

    await toggle();
    await screen.findByTestId('graph-canvas');
    /*
      The GRAPH read specifically. The child unmounts on collapse, so remounting it
      re-subscribes the type-catalog query too — that one is a small cached list the page
      reads anyway, while the traversal is the expensive call this asserts against.
    */
    const graphReads = mockGet.mock.calls.filter(([url]) => String(url).includes('/graph'));
    expect(graphReads).toHaveLength(0);
  });
});

describe('depth is the reader’s lever', () => {
  it('re-reads at the pressed depth', async () => {
    mountPanel();
    await screen.findByTestId('graph-canvas');
    mockGet.mockClear();

    await userEvent.click(screen.getByTestId('graph-panel-depth-4'));
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith(expect.stringContaining('depth=4')));
  });

  it('keeps the earlier depth cached, so stepping back down is free', async () => {
    mountPanel();
    await screen.findByTestId('graph-canvas');

    await userEvent.click(screen.getByTestId('graph-panel-depth-3'));
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith(expect.stringContaining('depth=3')));
    mockGet.mockClear();

    // Depth rides in the query key, so depth 2 is a warm entry rather than a new read.
    await userEvent.click(screen.getByTestId('graph-panel-depth-2'));
    await waitFor(() => expect(depthInput(2)).toBeChecked());
    expect(mockGet).not.toHaveBeenCalled();
  });
});

describe('reading a dense neighbourhood', () => {
  it('offers zoom controls that change the canvas transform', async () => {
    mountPanel();
    const canvas = await screen.findByTestId('graph-canvas');
    const initial = canvas.getAttribute('data-scale');

    await userEvent.click(screen.getByTestId('graph-zoom-in'));
    expect(Number(canvas.getAttribute('data-scale'))).toBeGreaterThan(Number(initial));
    expect(screen.getByTestId('graph-zoom-level')).not.toHaveTextContent('100%');

    // Reset returns to the fitted view, so a reader can always get back.
    await userEvent.click(screen.getByTestId('graph-zoom-reset'));
    expect(canvas.getAttribute('data-scale')).toBe('1');
    expect(screen.getByTestId('graph-zoom-level')).toHaveTextContent('100%');
  });

  it('names the zoom controls, since a magnifier glyph is not a label', async () => {
    mountPanel();
    await screen.findByTestId('graph-canvas');

    for (const testId of ['graph-zoom-in', 'graph-zoom-out', 'graph-zoom-reset']) {
      expect(screen.getByTestId(testId)).toHaveAttribute('aria-label');
    }
  });

  it('renders NO filter bar when neither axis could change the picture', async () => {
    // One kind, one relationship type. A chip whose only effect is to remove everything
    // else is the dead affordance this component set refuses everywhere else.
    mountPanel();
    await screen.findByTestId('graph-canvas');

    expect(screen.queryByTestId('graph-filter-bar')).not.toBeInTheDocument();
  });

  it('offers chips for what is actually on screen, counted', async () => {
    mockGet.mockResolvedValue({ data: mixedNeighborhood() });
    mountPanel();
    await screen.findByTestId('graph-canvas');

    // Kinds count NODES, types count EDGES — each chip counts what it selects.
    expect(screen.getByTestId('graph-filter-kind-entity')).toHaveTextContent('2');
    expect(screen.getByTestId('graph-filter-kind-asset')).toHaveTextContent('1');
    expect(screen.getByTestId('graph-filter-type-shotAt')).toBeInTheDocument();
    expect(screen.getByTestId('graph-filter-type-mentions')).toBeInTheDocument();
    // A type the graph does not contain is never offered.
    expect(screen.queryByTestId('graph-filter-type-crewedBy')).not.toBeInTheDocument();
  });

  it('makes the chips real TOGGLES, with state the platform reports', async () => {
    /*
      They are `ToggleButton`s from the design system rather than `Button`s coloured to look
      selected. The distinction is not cosmetic: `aria-pressed` is what tells a screen
      reader the filter is on, and a hand-rolled pressed LOOK would leave a theme change
      free to drift it away from every other toggle in the app.
    */
    mockGet.mockResolvedValue({ data: mixedNeighborhood() });
    mountPanel();
    await screen.findByTestId('graph-canvas');

    const chip = screen.getByTestId('graph-filter-kind-entity');
    expect(chip).toHaveAttribute('aria-pressed', 'false');

    await userEvent.click(chip);
    await waitFor(() => expect(chip).toHaveAttribute('aria-pressed', 'true'));

    // "All" is the CLEARED state rather than a toggle, so it annotates differently.
    const all = screen.getByTestId('graph-filter-kind-all');
    expect(all).not.toHaveAttribute('aria-pressed');
    await userEvent.click(all);
    await waitFor(() => expect(all).toHaveAttribute('aria-current', 'true'));
    expect(chip).toHaveAttribute('aria-pressed', 'false');
  });

  it('narrows the canvas WITHOUT another read', async () => {
    mockGet.mockResolvedValue({ data: mixedNeighborhood() });
    mountPanel();
    await screen.findByTestId('graph-canvas');
    expect(screen.getByTestId('graph-node-asset-1')).toBeInTheDocument();
    mockGet.mockClear();

    // Keep entities only: the asset node goes, and no traversal is paid for it.
    await userEvent.click(screen.getByTestId('graph-filter-kind-entity'));
    await waitFor(() => expect(screen.queryByTestId('graph-node-asset-1')).not.toBeInTheDocument());
    expect(mockGet.mock.calls.filter(([url]) => String(url).includes('/graph'))).toHaveLength(0);
    // The focus survives a filter over its own kind.
    expect(screen.getByTestId(`graph-node-${ENTITY_ID}`)).toBeInTheDocument();
  });

  it('says a filter emptied the canvas, not that the entity has no neighbourhood', async () => {
    mockGet.mockResolvedValue({ data: mixedNeighborhood() });
    mountPanel();
    await screen.findByTestId('graph-canvas');

    // Entities only AND `mentions` only: `mentions` is carried by the asset edge, so the
    // two together match nothing. Recoverable, and it must say so rather than claim the
    // entity is unconnected.
    await userEvent.click(screen.getByTestId('graph-filter-kind-entity'));
    await userEvent.click(screen.getByTestId('graph-filter-type-mentions'));

    const emptied = await screen.findByTestId('graph-filtered-empty');
    expect(emptied).toBeInTheDocument();
    expect(screen.queryByTestId('graph-empty')).not.toBeInTheDocument();
  });
});
describe('the accessible twin', () => {
  it('switches to the table with NO second read', async () => {
    mountPanel();
    await screen.findByTestId('graph-canvas');
    mockGet.mockClear();

    await userEvent.click(screen.getByTestId('graph-panel-view-list'));
    await screen.findByTestId('graph-list');

    // One read, two renderings — the same guarantee the modal makes.
    expect(mockGet).not.toHaveBeenCalled();
    expect(screen.queryByTestId('graph-canvas')).not.toBeInTheDocument();
  });
});

describe('failure is scoped to the panel', () => {
  it('offers a retry and leaves the rest of the page alone', async () => {
    mockGet.mockRejectedValue(new Error('neptune is down'));
    mountPanel();

    const error = await screen.findByTestId('graph-error');
    expect(error).toBeInTheDocument();
    // The disclosure survives, so the reader can collapse the failure away.
    expect(screen.getByTestId('entity-graph-panel-toggle')).toBeInTheDocument();
  });
});
