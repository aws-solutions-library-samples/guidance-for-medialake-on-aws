/**
 * NodeVersionHistoryDialog — loading, error, empty and populated states.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { NodeSummary, VersionSummary } from '@/features/workflow-canvas/api/nodeTypes';

const useNodeVersions = vi.fn();
vi.mock('@/features/workflow-canvas/api/nodeHooks', () => ({
  useNodeVersions: (id: string) => useNodeVersions(id),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts?.date ? `${key} ${String(opts.date)}` : key,
  }),
}));

import { NodeVersionHistoryDialog } from '../components/NodeVersionHistoryDialog';

const node = { nodeId: 's3-copy', latestVersion: '1.2.3' } as unknown as NodeSummary;

function renderDialog(state: Partial<ReturnType<typeof useNodeVersions>>) {
  useNodeVersions.mockReturnValue({ data: undefined, isLoading: false, isError: false, ...state });
  return render(<NodeVersionHistoryDialog node={node} isOpen onClose={() => {}} />);
}

describe('NodeVersionHistoryDialog', () => {
  it('announces a load failure instead of pretending the node has no versions', () => {
    renderDialog({ isError: true });
    expect(screen.getByRole('alert')).toHaveTextContent('NODES.VERSION_HISTORY_ERROR');
    expect(screen.queryByText('NODES.VERSION_HISTORY_EMPTY')).toBeNull();
  });

  it('says so when there are no versions', () => {
    renderDialog({ data: [] });
    expect(screen.getByText('NODES.VERSION_HISTORY_EMPTY')).toBeInTheDocument();
  });

  it('renders each version with its release day, kind and notes, marking the latest', () => {
    const versions: VersionSummary[] = [
      {
        version: '1.2.3',
        releasedAt: '2026-09-19T00:00:00Z',
        changeKind: 'fix',
        releaseNotes: 'Fixes **retries**.',
      } as VersionSummary,
      {
        version: '1.2.0',
        releasedAt: '2026-08-01T00:00:00Z',
        changeKind: 'feature',
      } as VersionSummary,
    ];
    renderDialog({ data: versions });
    expect(screen.getByText('1.2.3')).toBeInTheDocument();
    expect(screen.getByText('NODES.VERSION_HISTORY_LATEST')).toBeInTheDocument();
    expect(screen.getByText('NODES.CHANGE_KIND.FIX')).toBeInTheDocument();
    expect(screen.getByText('NODES.CHANGE_KIND.FEATURE')).toBeInTheDocument();
    expect(screen.getByText('retries')).toBeInTheDocument();
    expect(screen.getByText('NODES.VERSION_HISTORY_NO_NOTES')).toBeInTheDocument();
    // The release day, not the previous evening in a western zone.
    expect(screen.getByText(/VERSION_HISTORY_RELEASED .*19/)).toBeInTheDocument();
  });

  it('does not fetch while closed', () => {
    useNodeVersions.mockReturnValue({ data: undefined, isLoading: false, isError: false });
    render(<NodeVersionHistoryDialog node={node} isOpen={false} onClose={() => {}} />);
    expect(useNodeVersions).toHaveBeenLastCalledWith('');
  });
});
