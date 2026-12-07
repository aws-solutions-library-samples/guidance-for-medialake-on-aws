/**
 * ProvenanceLine — Unit Tests
 *
 * Validates: producing pipeline/node/when rendering, the execution link,
 * consumed-input rendering with visibly redacted entries (honest
 * cardinality), and the additive no-render states (loading / error / no
 * producing run).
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

import { ProvenanceLine } from '../metadata/ProvenanceLine';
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
      nodeId: 'transcode-video',
      nodeVersion: '2.1.0',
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

describe('ProvenanceLine', () => {
  beforeEach(() => {
    mockUseProvenance.mockReset();
  });

  it('renders pipeline, node, timestamp, and execution link', () => {
    setData(provenance());
    const onOpen = vi.fn();
    render(<ProvenanceLine assetId="asset-1" representationId="rep-1" onOpenExecution={onOpen} />);

    expect(screen.getByTestId('provenance-line')).toBeInTheDocument();
    expect(screen.getByText(/pl-proxy/)).toBeInTheDocument();
    expect(screen.getByText(/PROVENANCE\.NODE.*transcode-video.*2\.1\.0/)).toBeInTheDocument();
    expect(screen.getByText(/PROVENANCE\.PRODUCED_AT/)).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('provenance-view-execution'));
    expect(onOpen).toHaveBeenCalledWith('pr-001');
  });

  it('renders readable inputs and visibly redacted entries with honest cardinality', () => {
    setData(
      provenance({
        inputs: [
          { redacted: false, representationId: 'rep-in-1', assetId: 'asset-2' },
          { redacted: true },
          { redacted: false, representationId: 'rep-in-3', assetId: 'asset-4' },
        ],
      })
    );
    render(<ProvenanceLine assetId="asset-1" representationId="rep-1" />);

    expect(screen.getAllByTestId('provenance-input')).toHaveLength(2);
    expect(screen.getAllByTestId('provenance-input-redacted')).toHaveLength(1);
    // 3 entries total — the redacted stub is never dropped.
    expect(screen.getByTestId('provenance-inputs').children).toHaveLength(3);
    expect(screen.getByText('PROVENANCE.REDACTED_INPUT')).toBeInTheDocument();
  });

  it('renders nothing while loading', () => {
    mockUseProvenance.mockReturnValue({ data: undefined, isPending: true, isError: false });
    const { container } = render(<ProvenanceLine assetId="asset-1" representationId="rep-1" />);
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing on error (403/404 stays additive)', () => {
    mockUseProvenance.mockReturnValue({ data: undefined, isPending: false, isError: true });
    const { container } = render(<ProvenanceLine assetId="asset-1" representationId="rep-1" />);
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing when the representation has no producing run', () => {
    setData(provenance({ producedBy: null, pipelineRun: null }));
    const { container } = render(<ProvenanceLine assetId="asset-1" representationId="rep-1" />);
    expect(container).toBeEmptyDOMElement();
  });

  it('labels a draft-produced representation as a draft', () => {
    setData(
      provenance({
        pipelineRun: {
          pipelineRunId: 'pr-002',
          pipelineId: 'pl-proxy',
          manifestDigest: 'sha256:def',
          pipelineVersion: '',
          draftId: 'draft-1',
        },
      })
    );
    render(<ProvenanceLine assetId="asset-1" representationId="rep-1" />);
    expect(screen.getByText(/PROVENANCE\.DRAFT/)).toBeInTheDocument();
  });
});

describe('ProvenanceLine pipeline label', () => {
  beforeEach(() => {
    mockUseProvenance.mockReset();
  });

  it('prefers the friendly pipeline name over the id', () => {
    setData(provenance());
    render(
      <ProvenanceLine
        assetId="asset-1"
        representationId="rep-1"
        pipelineNames={new Map([['pl-proxy', 'Default-Video-Pipeline']])}
      />
    );

    expect(screen.getByText(/Default-Video-Pipeline/)).toBeInTheDocument();
    expect(screen.queryByText(/pl-proxy/)).not.toBeInTheDocument();
  });

  it('shortens a UUID-ish id when no name is available', () => {
    // The line used to paste a full UUID into prose.
    setData(
      provenance({
        pipelineRun: {
          pipelineRunId: 'pr-003',
          pipelineId: '5a0aa272-15d3-4636-96fd-211eaccbaab9',
          manifestDigest: 'sha256:abc',
          pipelineVersion: '3',
          draftId: '',
        },
      })
    );
    render(<ProvenanceLine assetId="asset-1" representationId="rep-1" />);

    expect(screen.getByText(/5a0aa272…/)).toBeInTheDocument();
    expect(screen.queryByText(/211eaccbaab9/)).not.toBeInTheDocument();
  });

  it('omits the version chip when the graph reports it as "unknown"', () => {
    // Regression: this rendered the literal "vunknown".
    setData(
      provenance({
        pipelineRun: {
          pipelineRunId: 'pr-004',
          pipelineId: 'pl-proxy',
          manifestDigest: 'sha256:abc',
          pipelineVersion: 'unknown',
          draftId: '',
        },
      })
    );
    render(
      <ProvenanceLine
        assetId="asset-1"
        representationId="rep-1"
        pipelineNames={new Map([['pl-proxy', 'Proxy']])}
      />
    );

    // The version string is not rendered at all (i18n is stubbed in tests, so
    // assert on the KEY rather than the formatted "v{{version}}" output).
    expect(screen.queryByText(/PIPELINE_VERSION/)).not.toBeInTheDocument();
    expect(screen.queryByText(/unknown/)).not.toBeInTheDocument();
    expect(screen.getByText(/Proxy/)).toBeInTheDocument();
  });

  it('still shows a real version', () => {
    setData(provenance());
    render(
      <ProvenanceLine
        assetId="asset-1"
        representationId="rep-1"
        pipelineNames={new Map([['pl-proxy', 'Proxy']])}
      />
    );
    expect(screen.getByText(/PIPELINE_VERSION/)).toBeInTheDocument();
    expect(screen.getByText(/"version":"12"/)).toBeInTheDocument();
  });
});

describe('ProvenanceLine vs a visible run card', () => {
  beforeEach(() => {
    mockUseProvenance.mockReset();
  });

  it('stands down when the producing run is already a card on the surface', () => {
    // The whole reason this prop exists. The run card names the pipeline, its
    // version, its status AND the specific step that made this representation
    // (`made by register_scrub`, deep-linked to that step's logs). This card
    // named the same pipeline and the node TYPE — the same fact, told worse, once
    // per representation. On a one-run video asset that was five "Produced by
    // Default-Video-Pipeline" on a single screen.
    setData(provenance());
    const { container } = render(
      <ProvenanceLine
        assetId="asset-1"
        representationId="rep-1"
        visibleExecutionIds={new Set(['pr-001'])}
      />
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('still renders when the producing run is NOT on the surface', () => {
    // The case it was designed for: a run beyond the fetched page, a draft, or
    // another asset's pipeline. Here its pipeline/node/when is the only account
    // of where the representation came from.
    setData(provenance());
    render(
      <ProvenanceLine
        assetId="asset-1"
        representationId="rep-1"
        visibleExecutionIds={new Set(['some-other-run'])}
      />
    );
    expect(screen.getByTestId('provenance-line')).toBeInTheDocument();
  });

  it('renders unconditionally when the caller passes no run list', () => {
    // A surface with no run cards has nothing to duplicate.
    setData(provenance());
    render(<ProvenanceLine assetId="asset-1" representationId="rep-1" />);
    expect(screen.getByTestId('provenance-line')).toBeInTheDocument();
  });

  it('renders when the run-graph reports no pipeline run to compare', () => {
    // No pipelineRunId means the suppression check has nothing to match, and the
    // producing node run is still worth stating.
    setData(provenance({ pipelineRun: null }));
    render(
      <ProvenanceLine
        assetId="asset-1"
        representationId="rep-1"
        visibleExecutionIds={new Set(['pr-001'])}
      />
    );
    expect(screen.getByTestId('provenance-line')).toBeInTheDocument();
  });
});
