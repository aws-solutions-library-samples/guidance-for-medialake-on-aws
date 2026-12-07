/**
 * ProducedRepProvenance — Unit Tests.
 *
 * The point of this component is what it does NOT render. It lives inside a run
 * card's produced row, so it must carry only the facts that row lacks. Before
 * this split, a full provenance card sat below the run list and repeated the
 * run's pipeline name once per representation — five "Produced by
 * Default-Video-Pipeline" on one screen for a single run — plus the node TYPE,
 * identical in every card, while the row above already named the specific step.
 *
 * So the assertions below are deliberately two-sided: the additive facts are
 * present, and the duplicated ones are absent.
 */

import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key} ${JSON.stringify(params)}` : key,
  }),
}));

const mockUseProvenance = vi.fn();
vi.mock('../../api/provenance', () => ({
  useRepresentationProvenance: (...args: unknown[]) => mockUseProvenance(...args),
}));

// The explorer is a full-screen graph with its own data fetching; this suite is
// about whether the row OFFERS it, not about the graph.
vi.mock('../lineage/LineageExplorer', () => ({
  LineageExplorer: ({ isOpen }: { isOpen: boolean }) =>
    isOpen ? <div data-testid="lineage-explorer" /> : null,
}));

import { ProducedRepProvenance } from '../metadata/ProducedRepProvenance';
import type { RepresentationProvenance } from '../../api/provenance';

function provenance(overrides: Partial<RepresentationProvenance> = {}): RepresentationProvenance {
  return {
    representation: {
      representationId: 'rep-1',
      assetId: 'asset-1',
      purposes: ['proxy/viewing'],
    },
    producedBy: {
      nodeRunId: 'nr-001',
      nodeId: 'representation-register',
      nodeVersion: '1.0.0',
      nodeInstanceId: 'ni-1',
      status: 'succeeded',
      startedAt: '2026-07-13T10:15:00Z',
      completedAt: '2026-07-13T10:15:48Z',
      isTest: false,
    },
    pipelineRun: {
      pipelineRunId: 'pr-001',
      pipelineId: 'pl-proxy',
      manifestDigest: 'sha256:abc',
      pipelineVersion: '12',
      draftId: '',
    },
    inputs: [],
    ...overrides,
  };
}

function setData(data: RepresentationProvenance | null) {
  mockUseProvenance.mockReturnValue({ data, isPending: false, isError: false });
}

describe('ProducedRepProvenance', () => {
  beforeEach(() => mockUseProvenance.mockReset());

  it('carries the per-representation produced time', () => {
    // The run card knows when the RUN started. A 31-minute video pipeline
    // finishes its four outputs at four different times, and only the
    // per-representation record knows them.
    setData(provenance());
    render(<ProducedRepProvenance assetId="asset-1" representationId="rep-1" />);

    expect(screen.getByTestId('produced-rep-provenance')).toBeInTheDocument();
    expect(screen.getByText(/PROVENANCE\.PRODUCED_AT/)).toBeInTheDocument();
  });

  it('does NOT repeat the pipeline or the node — the run card owns those', () => {
    setData(provenance());
    render(<ProducedRepProvenance assetId="asset-1" representationId="rep-1" />);

    expect(screen.queryByText(/PROVENANCE\.PRODUCED_BY/)).not.toBeInTheDocument();
    expect(screen.queryByText(/PROVENANCE\.NODE/)).not.toBeInTheDocument();
    expect(screen.queryByText(/representation-register/)).not.toBeInTheDocument();
    expect(screen.queryByText(/pl-proxy/)).not.toBeInTheDocument();
  });

  it('offers no second "view execution" — the card it sits in opens that run', () => {
    setData(provenance());
    render(
      <ProducedRepProvenance assetId="asset-1" representationId="rep-1" onOpenExecution={vi.fn()} />
    );
    expect(screen.queryByTestId('provenance-view-execution')).not.toBeInTheDocument();
  });

  it('opens the lineage explorer for its own representation', () => {
    setData(provenance());
    render(<ProducedRepProvenance assetId="asset-1" representationId="rep-1" />);

    expect(screen.queryByTestId('lineage-explorer')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('produced-explore-lineage'));
    expect(screen.getByTestId('lineage-explorer')).toBeInTheDocument();
  });

  it('keeps consumed-input cardinality honest, including redacted stubs', () => {
    setData(
      provenance({
        inputs: [
          { redacted: false, representationId: 'rep-in-1', assetId: 'asset-2' },
          { redacted: true },
        ],
      })
    );
    render(<ProducedRepProvenance assetId="asset-1" representationId="rep-1" />);

    expect(screen.getByTestId('provenance-inputs').children).toHaveLength(2);
    expect(screen.getByTestId('provenance-input-redacted')).toBeInTheDocument();
  });

  it('renders no inputs heading when the run-graph recorded none', () => {
    // Which is every pipeline-registered representation today: the middleware
    // stamps `consumed` only from `{{assets.*}}` config refs, and the register
    // nodes address their input as `{{nodes.*.output.asset_id}}`. A standing
    // "inputs: none" row would read as a fact rather than a collection gap.
    setData(provenance({ inputs: [] }));
    render(<ProducedRepProvenance assetId="asset-1" representationId="rep-1" />);

    expect(screen.queryByTestId('provenance-inputs')).not.toBeInTheDocument();
    expect(screen.queryByText(/PROVENANCE\.INPUTS/)).not.toBeInTheDocument();
  });

  it('stays additive while loading, on error, and with no producing run', () => {
    mockUseProvenance.mockReturnValue({ data: undefined, isPending: true, isError: false });
    const loading = render(<ProducedRepProvenance assetId="a" representationId="r" />);
    expect(loading.container).toBeEmptyDOMElement();
    loading.unmount();

    mockUseProvenance.mockReturnValue({ data: undefined, isPending: false, isError: true });
    const errored = render(<ProducedRepProvenance assetId="a" representationId="r" />);
    expect(errored.container).toBeEmptyDOMElement();
    errored.unmount();

    // A connector-discovered source_original has no producing run (404 → null).
    setData(provenance({ producedBy: null, pipelineRun: null }));
    const orphan = render(<ProducedRepProvenance assetId="a" representationId="r" />);
    expect(orphan.container).toBeEmptyDOMElement();
  });
});
