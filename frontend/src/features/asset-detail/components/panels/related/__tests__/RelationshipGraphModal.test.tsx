/**
 * RelationshipGraphModal — Component Tests.
 *
 * Lazy fetch on open, radial layout, kind filter re-query, node navigation,
 * time-anchored edge styling, honest empty state.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

const navigateMock = vi.fn();
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigateMock,
}));

const graphMock = vi.fn();
vi.mock('../../../../api/graph', () => ({
  useAssetGraph: (assetId: string, kinds: string[], enabled: boolean) =>
    graphMock(assetId, kinds, enabled),
}));

import { RelationshipGraphModal } from '../RelationshipGraphModal';
import { layoutGraph } from '../graph-layout';
import type { AssetGraph } from '../../../../api/graph';

const graph: AssetGraph = {
  assetId: 'ast-me',
  depth: 1,
  nodes: [
    { id: 'ast-me', kind: 'asset', name: 'Aurora Trailer' },
    { id: 'ast-clip', kind: 'asset', name: 'Social 15s' },
    { id: 'ent-topic', kind: 'entity', name: 'Coastal tourism' },
  ],
  edges: [
    { id: 'e1', source: 'ast-clip', target: 'ast-me', label: 'DERIVED_AS_SUBASSET' },
    {
      id: 'e2',
      source: 'ent-topic',
      target: 'ast-me',
      label: 'aboutTopic',
      timeAnchored: true,
      confidence: 0.87,
    },
  ],
};

afterEach(() => {
  cleanup();
  graphMock.mockReset();
  navigateMock.mockReset();
});

describe('layoutGraph', () => {
  it('centers this asset and rings the neighbors', () => {
    const nodes = layoutGraph(graph, 'ast-me');
    const center = nodes.find((n) => n.isCenter);
    expect(center?.id).toBe('ast-me');
    const ring = nodes.filter((n) => !n.isCenter);
    expect(ring).toHaveLength(2);
    // Neighbors sit at RADIUS from center.
    for (const node of ring) {
      const dx = node.x - (center?.x ?? 0);
      const dy = node.y - (center?.y ?? 0);
      expect(Math.round(Math.hypot(dx, dy))).toBe(170);
    }
  });
});

describe('RelationshipGraphModal', () => {
  it('fetches lazily (enabled follows isOpen)', () => {
    graphMock.mockReturnValue({ data: undefined, isLoading: false });
    render(<RelationshipGraphModal assetId="ast-me" isOpen={false} onClose={() => {}} />);
    expect(graphMock).toHaveBeenCalledWith('ast-me', [], false);
  });

  it('renders nodes/edges, dashes time-anchored edges, navigates on asset node click', async () => {
    graphMock.mockReturnValue({ data: graph, isLoading: false });
    render(<RelationshipGraphModal assetId="ast-me" isOpen onClose={() => {}} />);

    const modal = screen.getByTestId('relationship-graph-modal');
    expect(modal.querySelectorAll('[data-node-kind]')).toHaveLength(3);
    // Time-anchored edge is dashed (stroke-dasharray class).
    expect(modal.querySelector('[class*="stroke-dasharray"]')).not.toBeNull();

    await userEvent.click(screen.getByRole('button', { name: 'Social 15s' }));
    expect(navigateMock).toHaveBeenCalledWith({
      to: '/assets/$assetId',
      params: { assetId: 'ast-clip' },
    });
  });

  it('re-queries per kind filter', async () => {
    graphMock.mockReturnValue({ data: graph, isLoading: false });
    render(<RelationshipGraphModal assetId="ast-me" isOpen onClose={() => {}} />);

    await userEvent.click(
      screen.getByRole('button', { name: 'DETAIL.SHELL.RELATED.GRAPH.FILTER_ASSETS' })
    );
    expect(graphMock).toHaveBeenLastCalledWith('ast-me', ['asset'], true);

    await userEvent.click(
      screen.getByRole('button', { name: 'DETAIL.SHELL.RELATED.GRAPH.FILTER_ENTITIES' })
    );
    expect(graphMock).toHaveBeenLastCalledWith('ast-me', ['asset', 'entity'], true);
  });

  it('renders the honest empty state when only the center node returns', () => {
    graphMock.mockReturnValue({
      data: { assetId: 'ast-me', depth: 1, nodes: [graph.nodes[0]], edges: [] },
      isLoading: false,
    });
    render(<RelationshipGraphModal assetId="ast-me" isOpen onClose={() => {}} />);
    expect(screen.getByTestId('graph-empty')).toBeInTheDocument();
  });
});
