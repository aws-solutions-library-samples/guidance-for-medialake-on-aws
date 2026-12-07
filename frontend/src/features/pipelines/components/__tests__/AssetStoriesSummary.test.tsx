/**
 * AssetStoriesSummary — one line per story, with its completeness stated.
 */

import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, ...props }: { children: React.ReactNode; to: string }) => (
    <a href={props.to}>{children}</a>
  ),
}));

const { useAssetCorrelationsMock } = vi.hoisted(() => ({ useAssetCorrelationsMock: vi.fn() }));
vi.mock('../../api/correlations', () => ({ useAssetCorrelations: useAssetCorrelationsMock }));

import { AssetStoriesSummary } from '../AssetStoriesSummary';
import type { AssetCorrelationLine, AssetCorrelations } from '../../api/correlations';

function line(overrides: Partial<AssetCorrelationLine> = {}): AssetCorrelationLine {
  return {
    correlationId: 'story-a',
    snapshotRevision: 'r',
    executionCount: 2,
    byStatus: { succeeded: 2 },
    byStatusCategory: { terminal_success: 2 },
    terminalCount: 2,
    pipelineNames: ['Diarization', 'Interview extraction'],
    rootExecutionIds: ['p1'],
    firstStartTime: 1,
    lastEndTime: 2,
    unresolvedEdges: 0,
    graphComplete: true,
    final: true,
    ...overrides,
  };
}

function summary(overrides: Partial<AssetCorrelations> = {}): AssetCorrelations {
  return {
    assetId: 'ast-1',
    correlations: [line()],
    correlationCount: 1,
    uncorrelatedExecutionCount: 0,
    executionCount: 2,
    truncated: false,
    ...overrides,
  };
}

describe('AssetStoriesSummary', () => {
  beforeEach(() => {
    useAssetCorrelationsMock.mockReset();
    useAssetCorrelationsMock.mockReturnValue({ data: summary(), isLoading: false, error: null });
  });

  it('lists each story with neutral pipeline membership, count and a link', () => {
    render(<AssetStoriesSummary assetId="ast-1" />);
    const story = screen.getByTestId('asset-story-story-a');
    expect(
      screen.getByRole('list', { name: 'PIPELINES.CORRELATIONS.ASSET.PIPELINE_MEMBERS' })
    ).toHaveTextContent('Diarization');
    expect(story).toHaveTextContent('Interview extraction');
    expect(story).not.toHaveTextContent('→');
    expect(story).toHaveTextContent('"count":2');
    expect(story).toHaveTextContent('PIPELINES.CORRELATIONS.FINAL');
    expect(screen.getByRole('link')).toHaveAttribute(
      'href',
      '/workflows/correlations/$correlationId'
    );
  });

  it('renders nothing when the asset has no correlated runs', () => {
    useAssetCorrelationsMock.mockReturnValue({
      data: summary({ correlations: [], correlationCount: 0 }),
      isLoading: false,
      error: null,
    });
    const { container } = render(<AssetStoriesSummary assetId="ast-1" />);
    expect(container).toBeEmptyDOMElement();
  });

  it('flags a story whose graph is not whole', () => {
    useAssetCorrelationsMock.mockReturnValue({
      data: summary({
        correlations: [
          line({
            graphComplete: false,
            unresolvedEdges: 1,
            final: false,
            byStatus: { running: 1, succeeded: 1 },
          }),
        ],
      }),
      isLoading: false,
      error: null,
    });
    render(<AssetStoriesSummary assetId="ast-1" />);
    expect(screen.getByTestId('asset-story-incomplete')).toHaveTextContent('"count":1');
    expect(screen.getByTestId('asset-story-story-a')).toHaveTextContent('IN_PROGRESS');
  });

  it('says when the summary is truncated', () => {
    useAssetCorrelationsMock.mockReturnValue({
      data: summary({ truncated: true }),
      isLoading: false,
      error: null,
    });
    render(<AssetStoriesSummary assetId="ast-1" />);
    expect(screen.getByTestId('asset-stories-truncated')).toBeInTheDocument();
  });
});
