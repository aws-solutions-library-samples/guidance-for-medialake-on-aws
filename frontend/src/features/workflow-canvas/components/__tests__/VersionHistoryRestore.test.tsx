/**
 * Version History offers Restore on every version but the current one.
 */
import { render, screen } from '@/test/utils';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { VersionHistoryModal } from '../VersionHistoryModal';

vi.mock('@/features/pipelines/api/versions', () => ({
  usePipelineVersions: () => ({
    isLoading: false,
    data: {
      pipelineId: 'p1',
      currentVersion: 2,
      nextCursor: null,
      versions: [
        { version: 1, createdAt: '2026-11-27T00:27:00Z', pipelineId: 'p1' },
        { version: 2, createdAt: '2026-11-28T06:00:00Z', pipelineId: 'p1' },
      ],
    },
  }),
}));

describe('VersionHistoryModal restore', () => {
  it('offers Restore on the older version only and passes its number', async () => {
    const onRestore = vi.fn();
    render(<VersionHistoryModal isOpen onClose={vi.fn()} pipelineId="p1" onRestore={onRestore} />);
    const restore = await screen.findByRole('button', { name: 'Restore version 1' });
    expect(screen.queryByRole('button', { name: 'Restore version 2' })).not.toBeInTheDocument();
    await userEvent.click(restore);
    expect(onRestore).toHaveBeenCalledWith(1);
  });

  it('puts the Deployed chip on the deployed version, not the newer saved one', async () => {
    const { useWorkflowStore } = await import('../../store');
    useWorkflowStore.getState().actions.hydrateVersion(2, 'DEPLOYED', 1);
    render(<VersionHistoryModal isOpen onClose={vi.fn()} pipelineId="p1" onRestore={vi.fn()} />);
    const v1Row = (await screen.findByText('V1')).closest('div.rounded-lg') as HTMLElement;
    const v2Row = screen.getByText('V2').closest('div.rounded-lg') as HTMLElement;
    expect(v1Row).toHaveTextContent(/Deployed/);
    expect(v2Row).not.toHaveTextContent(/Deployed/);
  });

  it('shows no Restore without a handler', async () => {
    render(<VersionHistoryModal isOpen onClose={vi.fn()} pipelineId="p1" />);
    await screen.findByText('V1');
    expect(screen.queryByRole('button', { name: /^Restore version/ })).not.toBeInTheDocument();
  });
});
