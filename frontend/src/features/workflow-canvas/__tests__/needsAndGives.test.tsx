/**
 * The palette card's Needs / Gives summary.
 *
 * "What does this node need, and what does it give me" is the question a user
 * asks before dropping a node, and the ports only answer it after being read and
 * cross-referenced. This asserts the rendered summary, for the same reason the
 * reference affordance now has a rendering test: the data flows through several
 * optional hops, and every one of them type-checks while empty.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';
import { NodePaletteHoverCard } from '../components/NodePaletteHoverCard';
import type { NodeSummary } from '../api/nodeTypes';

function renderCard(node: NodeSummary): ReturnType<typeof render> {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const ui: ReactElement = (
    <QueryClientProvider client={client}>
      <NodePaletteHoverCard node={node} />
    </QueryClientProvider>
  );
  return render(ui);
}

const node = (over: Partial<NodeSummary> = {}): NodeSummary =>
  ({
    nodeId: 'audio-normalize',
    title: 'Audio Normalize (canonical WAV)',
    description: 'Normalise an audio asset to a canonical WAV.',
    category: 'Media Processing',
    latestVersion: '1.0.0',
    ...over,
  }) as unknown as NodeSummary;

describe('Needs / Gives', () => {
  it('summarises the ports, naming the kind and the shape', () => {
    renderCard(
      node({
        connections: {
          inputs: [{ name: 'source', kinds: ['audio'], label: 'Source Audio' }],
          outputs: [
            { name: 'normalized', kinds: ['data'], shape: 'asset_metadata', label: 'Normalized' },
          ],
        },
      } as unknown as Partial<NodeSummary>)
    );

    expect(screen.getByText('Needs:')).toBeInTheDocument();
    expect(screen.getByText('Source Audio (audio)')).toBeInTheDocument();
    expect(screen.getByText('Gives:')).toBeInTheDocument();
    expect(screen.getByText('Normalized (data: asset_metadata)')).toBeInTheDocument();
  });

  it('leaves failure paths and triggers out of the summary', () => {
    renderCard(
      node({
        connections: {
          inputs: [{ name: 'start', kinds: ['trigger'], label: 'Start' }],
          outputs: [
            { name: 'normalized', kinds: ['audio'], label: 'Normalized' },
            { name: 'failure', kinds: ['error'], label: 'Failure' },
          ],
        },
      } as unknown as Partial<NodeSummary>)
    );

    // Scoped to the summary: the card ALSO lists every port below it, which is a
    // separate pre-existing facet and does show the trigger and the error path.
    const summary = screen.getByText('Needs:').closest('dl');
    expect(summary).not.toBeNull();
    expect(summary!.textContent).toContain('Normalized (audio)');
    expect(summary!.textContent).not.toContain('Start');
    expect(summary!.textContent).not.toContain('Failure');
    // A node whose only input is a trigger needs nothing FROM another node.
    expect(summary!.textContent).toContain('—');
  });

  it('reads a catalog row seeded before the contract, via the legacy type list', () => {
    renderCard(
      node({
        connections: {
          inputs: [{ name: 'source', types: ['audio'], label: 'Source Audio' }],
          outputs: [{ name: 'out', types: ['data', 'face_clusters'], label: 'Clusters' }],
        },
      } as unknown as Partial<NodeSummary>)
    );

    expect(screen.getByText('Source Audio (audio)')).toBeInTheDocument();
    expect(screen.getByText('Clusters (data: face_clusters)')).toBeInTheDocument();
  });

  it('omits the summary entirely for a node with no ports', () => {
    renderCard(node());
    expect(screen.queryByText('Needs:')).not.toBeInTheDocument();
  });
});
