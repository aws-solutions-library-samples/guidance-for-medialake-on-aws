/**
 * The Graph Modal's behaviour — one class per acceptance clause.
 *
 * The query is exercised for REAL (mocked at `@/shared/api`, not at the hook), so
 * the rows prove the wire shape reaches the canvas rather than proving a mock was
 * called. That matters because a mocked hook cannot show
 * that a parameter rode in the query key, and the parameters are half of what
 * this story is.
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
import { allowedDepthCells, clampDepth } from '@/shared/components/graph';

/**
 * The radio input behind a depth cell's `data-testid`.
 *
 * The depth cells are a `SegmentedGroup`, which composes RAC's `Radio`: a real
 * `<input type="radio">` inside a visually-hidden span, with forwarded DOM props
 * (including `data-testid`) on the wrapping `<label>`. The selected state lives on
 * the INPUT, so asserting on the label would pass while the control said nothing.
 */
function depthInput(cell: number): HTMLInputElement {
  return within(screen.getByTestId(`graph-depth-${cell}`)).getByRole('radio') as HTMLInputElement;
}
import type { EntityGraph } from '../../api/graph';
import type { ViewGraphConfig } from '../types';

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
        undisplayedEdgeCount: 12,
      },
      {
        id: 'ent-studio',
        kind: 'entity',
        subtype: 'location',
        title: 'Estudio Tejo',
        tombstone: false,
        undisplayedEdgeCount: 0,
      },
      {
        id: 'asset-1',
        kind: 'asset',
        subtype: 'image',
        title: 'portrait.jpg',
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
    ],
    truncation: {
      nodes: { loaded: 3, total: 214, cap: 500, truncated: true },
      edgePageSize: 25,
    },
    ...overrides,
  };
}

function mountModal(
  graph: ViewGraphConfig | null = { enabled: true, defaultDepth: 2, allowedDepths: [1, 2, 3] },
  onClose = vi.fn()
) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <GraphModal entityId={ENTITY_ID} isOpen onClose={onClose} graph={graph} />
    </QueryClientProvider>
  );
  return { ...view, onClose };
}

beforeEach(() => {
  mockGet.mockReset();
  mockNavigate.mockReset();
  mockGet.mockResolvedValue({ data: neighborhood() });
});

describe('depth control (Rule: cells render only the view’s allowed subset)', () => {
  it('renders one cell per allowed depth and nothing else', async () => {
    mountModal({ enabled: true, defaultDepth: 2, allowedDepths: [1, 3] });
    await screen.findByTestId('graph-canvas');

    expect(screen.getByTestId('graph-depth-1')).toBeInTheDocument();
    expect(screen.getByTestId('graph-depth-3')).toBeInTheDocument();
    // 2 is the view's default but NOT in its allowed list — offering it would make
    // the modal the authority on a constraint the definition owns.
    expect(screen.queryByTestId('graph-depth-2')).not.toBeInTheDocument();
  });

  it('opens at the view’s default depth and queries it', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');

    expect(depthInput(2)).toBeChecked();
    expect(mockGet).toHaveBeenCalledWith(expect.stringContaining('depth=2'));
  });

  it('falls back to an allowed cell when the default is not among them', async () => {
    mountModal({ enabled: true, defaultDepth: 5, allowedDepths: [1, 2] });
    await screen.findByTestId('graph-canvas');
    expect(depthInput(1)).toBeChecked();
  });

  it('re-queries at the pressed depth', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    mockGet.mockClear();

    await userEvent.click(screen.getByTestId('graph-depth-3'));
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith(expect.stringContaining('depth=3')));
  });

  describe('the pure halves', () => {
    it('clamps a default depth into 1..5 and defaults to 2', () => {
      expect(clampDepth(undefined)).toBe(2);
      expect(clampDepth(9)).toBe(5);
      expect(clampDepth(0)).toBe(1);
      expect(clampDepth(3)).toBe(3);
    });

    it('drops out-of-range and duplicate allowed depths, and sorts', () => {
      expect(allowedDepthCells({ allowedDepths: [3, 1, 3, 0, 9, 2] } as ViewGraphConfig)).toEqual([
        1, 2, 3,
      ]);
    });

    it('falls back to the default alone when no depths are allowed', () => {
      expect(allowedDepthCells({ defaultDepth: 3, allowedDepths: [] } as ViewGraphConfig)).toEqual([
        3,
      ]);
      expect(allowedDepthCells(null)).toEqual([2]);
    });
  });
});

describe('relationship filter chips (Rule: reconcile with the All toggle)', () => {
  it('builds a chip per relationship type present in the neighborhood', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');

    expect(screen.getByTestId('graph-filter-shotAt')).toBeInTheDocument();
    expect(screen.getByTestId('graph-filter-mentions')).toBeInTheDocument();
  });

  it('starts on All, which reads active while nothing is selected', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    expect(screen.getByTestId('graph-filter-all')).toHaveAttribute('aria-current', 'true');
  });

  it('sends the selection and clears All when a type is pressed', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    mockGet.mockClear();

    await userEvent.click(screen.getByTestId('graph-filter-shotAt'));

    await waitFor(() =>
      expect(mockGet).toHaveBeenCalledWith(expect.stringContaining('relationshipTypes=shotAt'))
    );
    expect(screen.getByTestId('graph-filter-all')).not.toHaveAttribute('aria-current');
    expect(screen.getByTestId('graph-filter-shotAt')).toHaveAttribute('aria-pressed', 'true');
  });

  it('All clears the selection rather than adding to it', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    await userEvent.click(screen.getByTestId('graph-filter-shotAt'));
    mockGet.mockClear();

    await userEvent.click(screen.getByTestId('graph-filter-all'));

    await waitFor(() => expect(mockGet).toHaveBeenCalled());
    // Unfiltered means the parameter is OMITTED — the server treats a
    // present-but-empty list as a typed 400 rather than "no filter".
    expect(mockGet.mock.calls[mockGet.mock.calls.length - 1]![0]).not.toContain(
      'relationshipTypes'
    );
  });

  it('keeps every chip reachable after filtering to one type', async () => {
    // The narrowed response lists only the surviving type, so a vocabulary derived
    // from the CURRENT response would strand the reader with a single chip.
    mountModal();
    await screen.findByTestId('graph-canvas');
    const narrowed = neighborhood();
    narrowed.edges = [narrowed.edges[0]!];
    mockGet.mockResolvedValue({ data: narrowed });

    await userEvent.click(screen.getByTestId('graph-filter-shotAt'));

    await waitFor(() => expect(screen.getByTestId('graph-filter-mentions')).toBeInTheDocument());
  });
});

describe('the canvas', () => {
  it('draws the focus larger than its neighbours', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');

    const focus = screen.getByTestId(`graph-node-${ENTITY_ID}`);
    const neighbour = screen.getByTestId('graph-node-ent-studio');
    expect(focus).toHaveAttribute('data-focus-node', 'true');
    expect(neighbour).not.toHaveAttribute('data-focus-node');
    // the design system's focus r34 / neighbour r25, and the paired stroke weights.
    expect(focus.querySelector('circle')).toHaveAttribute('r', '34');
    expect(focus.querySelector('circle')).toHaveAttribute('stroke-width', '2.6');
    expect(neighbour.querySelector('circle')).toHaveAttribute('r', '25');
    expect(neighbour.querySelector('circle')).toHaveAttribute('stroke-width', '1.6');
  });

  it('dashes a time-anchored edge and leaves a plain one solid', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');

    const anchored = screen.getByTestId('graph-edge-rel-1').querySelector('line');
    const plain = screen.getByTestId('graph-edge-rel-2').querySelector('line');
    expect(anchored).toHaveAttribute('data-time-anchored', 'true');
    expect(anchored).toHaveAttribute('stroke-dasharray', '4 3');
    expect(plain).toHaveAttribute('data-time-anchored', 'false');
    expect(plain).not.toHaveAttribute('stroke-dasharray');
  });

  it('prints the range in a time-anchored edge label', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    expect(screen.getByTestId('graph-edge-rel-1')).toHaveTextContent(
      'shotAt · 2024-03-04–2024-07-19'
    );
  });
});

describe('the +N truncation chip is COUNT-ONLY', () => {
  it('renders the withheld count for a node that has one', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    expect(screen.getByTestId(`graph-truncation-${ENTITY_ID}`)).toHaveTextContent('+12');
  });

  it('is NOT interactive — there is no cursor to load a next edge page yet', async () => {
    // The spec defers OQ-2, so a pressable chip would open nothing. This row
    // is the one that must change when the cursor lands.
    mountModal();
    await screen.findByTestId('graph-canvas');

    const chip = screen.getByTestId(`graph-truncation-${ENTITY_ID}`);
    expect(chip).toHaveAttribute('aria-hidden', 'true');
    expect(chip.getAttribute('role')).toBeNull();
    expect(chip.querySelector('button')).toBeNull();
  });

  it('gives a node with nothing withheld no chip at all', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    expect(screen.queryByTestId('graph-truncation-ent-studio')).not.toBeInTheDocument();
  });
});

describe('the cap footer reads SERVER policy', () => {
  it('renders the loaded/total/cap the response carried', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');
    // Never a hardcoded 500: the numbers come off the wire.
    expect(screen.getByTestId('graph-cap-indicator')).toHaveTextContent('3');
    expect(screen.getByTestId('graph-cap-indicator')).toHaveTextContent('214,500');
  });

  it('reflects a different server cap without a client change', async () => {
    const custom = neighborhood();
    custom.truncation.nodes.cap = 250;
    mockGet.mockResolvedValue({ data: custom });
    mountModal();
    await screen.findByTestId('graph-canvas');
    expect(screen.getByTestId('graph-cap-indicator')).toHaveTextContent('250');
  });
});

describe('navigation (Rule: node click opens the target, modal closes)', () => {
  it('opens an entity node’s resolved view and closes', async () => {
    const { onClose } = mountModal();
    await screen.findByTestId('graph-canvas');

    await userEvent.click(screen.getByTestId('graph-node-ent-studio'));

    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/metadata/entities/$entityId',
      params: { entityId: 'ent-studio' },
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('deep-links an asset node to asset detail instead', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');

    await userEvent.click(screen.getByTestId('graph-node-asset-1'));

    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/assets/$assetId',
      params: { assetId: 'asset-1' },
    });
  });

  it('is keyboard reachable and Enter-activatable', async () => {
    mountModal();
    await screen.findByTestId('graph-canvas');

    const node = screen.getByTestId('graph-node-ent-studio');
    expect(node).toHaveAttribute('role', 'button');
    expect(node).toHaveAttribute('tabindex', '0');
    node.focus();
    await userEvent.keyboard('{Enter}');
    expect(mockNavigate).toHaveBeenCalled();
  });

  it('retains a TOMBSTONE node and marks it, but never makes it pressable', async () => {
    // `/metadata/entities/$entityId` resolves the entity and renders a not-found
    // screen when it is gone, so a pressable tombstone lands the reader on a 404.
    // The platform rule is "retained and MARKED, never dropped, and never a link";
    // the breadcrumb crumb and the asset row already follow it.
    const withTombstone = neighborhood();
    withTombstone.nodes = withTombstone.nodes.map((node) =>
      node.id === 'ent-studio' ? { ...node, tombstone: true } : node
    );
    mockGet.mockResolvedValue({ data: withTombstone });
    mountModal();
    await screen.findByTestId('graph-canvas');

    const node = screen.getByTestId('graph-node-ent-studio');
    expect(node).toHaveAttribute('data-tombstone', 'true');
    // Still drawn, and still dashed — the marking, not the affordance.
    expect(node.querySelector('circle')).toHaveAttribute('stroke-dasharray', '3 2');
    // `img`, not `button`: it still needs a ROLE so its `aria-label` is exposed,
    // otherwise the inner <text> is read as a plain live title.
    expect(node).toHaveAttribute('role', 'img');
    expect(node.getAttribute('aria-label')).toContain('VIEW_RENDERER.GRAPH_TOMBSTONE_ANNOUNCEMENT');
    expect(node.getAttribute('tabindex')).toBeNull();

    await userEvent.click(node);
    expect(mockNavigate).not.toHaveBeenCalled();
  });

  it('leaves a live node pressable beside a tombstone', async () => {
    // The refusal above must be targeted, not a blanket "nothing navigates".
    const withTombstone = neighborhood();
    withTombstone.nodes = withTombstone.nodes.map((node) =>
      node.id === 'ent-studio' ? { ...node, tombstone: true } : node
    );
    mockGet.mockResolvedValue({ data: withTombstone });
    mountModal();
    await screen.findByTestId('graph-canvas');

    await userEvent.click(screen.getByTestId('graph-node-asset-1'));

    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/assets/$assetId',
      params: { assetId: 'asset-1' },
    });
  });
});

describe('honest states', () => {
  it('draws the designed empty neighborhood when nothing is connected', async () => {
    mockGet.mockResolvedValue({
      data: {
        focus: { entityId: ENTITY_ID, subtype: 'person', title: 'Ana', present: false },
        nodes: [],
        edges: [],
        truncation: {
          nodes: { loaded: 0, total: 0, cap: 500, truncated: false },
          edgePageSize: 25,
        },
      } satisfies EntityGraph,
    });
    mountModal();

    expect(await screen.findByTestId('graph-empty')).toBeInTheDocument();
    expect(screen.queryByTestId('graph-canvas')).not.toBeInTheDocument();
  });

  it('draws a MODAL-SCOPED error with retry, and retrying re-queries', async () => {
    mockGet.mockRejectedValue(new Error('neptune unavailable'));
    mountModal();

    const error = await screen.findByTestId('graph-error');
    expect(error).toBeInTheDocument();
    mockGet.mockResolvedValue({ data: neighborhood() });

    await userEvent.click(screen.getByText('VIEW_RENDERER.GRAPH_RETRY'));

    expect(await screen.findByTestId('graph-canvas')).toBeInTheDocument();
  });

  it('a timed-out read says so and offers the next shallower depth', async () => {
    const { ApiError } = await import('@/shared/api');
    mockGet.mockRejectedValue(
      new ApiError({ status: 504, error: { code: 'TIMEOUT', message: 'timed out' } } as never)
    );
    mountModal();

    const error = await screen.findByTestId('graph-error');
    expect(error).toHaveAttribute('data-timeout', 'true');
    expect(error).toHaveTextContent('VIEW_RENDERER.GRAPH_TIMEOUT');
    mockGet.mockResolvedValue({ data: neighborhood() });

    await userEvent.click(screen.getByTestId('graph-shallower'));

    // Depth 2 was the view default; depth 1 is the next allowed cell below it.
    await waitFor(() => expect(mockGet).toHaveBeenCalledWith(expect.stringContaining('depth=1')));
    expect(await screen.findByTestId('graph-canvas')).toBeInTheDocument();
  });

  it('offers no shallower depth for an ordinary failure', async () => {
    mockGet.mockRejectedValue(new Error('neptune unavailable'));
    mountModal();
    const error = await screen.findByTestId('graph-error');
    expect(error).not.toHaveAttribute('data-timeout');
    expect(screen.queryByTestId('graph-shallower')).not.toBeInTheDocument();
  });

  it('does not claim emptiness while the read is still in flight', async () => {
    // A held/queued query sits at `pending`, so "nothing here" may only be
    // claimed once a response has landed.
    let resolve: (value: unknown) => void = () => {};
    mockGet.mockReturnValue(new Promise((r) => (resolve = r)));
    mountModal();

    expect(screen.getByTestId('graph-pending')).toBeInTheDocument();
    expect(screen.queryByTestId('graph-empty')).not.toBeInTheDocument();

    resolve({ data: neighborhood() });
    expect(await screen.findByTestId('graph-canvas')).toBeInTheDocument();
  });
});

describe('session-only settings (Rule: reset on close)', () => {
  it('resets depth and filters when the modal closes', async () => {
    const { onClose } = mountModal();
    await screen.findByTestId('graph-canvas');

    await userEvent.click(screen.getByTestId('graph-depth-3'));
    await userEvent.click(screen.getByTestId('graph-filter-shotAt'));
    await userEvent.click(screen.getByTestId('graph-modal-close'));

    expect(onClose).toHaveBeenCalledTimes(1);
    // Reset happens on the CLOSE path, so a reopen cannot paint the previous
    // session's depth for a frame. Observed through the control's state, which is
    // the only thing a reader could see.
    expect(depthInput(2)).toBeChecked();
    // The "All" chip is still a `Button` with `aria-current` — see the FilterBar
    // comment: it is the cleared state of a multi-select group, not a radio.
    expect(screen.getByTestId('graph-filter-all')).toHaveAttribute('aria-current', 'true');
  });
});
