import type { ReactNode } from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

let user = { id: 'user-1', tenantId: 'tenant-1' };
const setProfileId = vi.fn();
const actions = {
  closeBin: vi.fn(),
  removeItem: vi.fn(),
  clearBin: vi.fn(),
  setProfileId,
  setActiveRunGroup: vi.fn(),
  setPanelWidth: vi.fn(),
};

vi.mock('@/features/auth', () => ({ useAuthUser: () => user }));
vi.mock('../store', () => ({
  useAssetBinView: () => 'bin',
  useActivityFocusId: () => null,
  useAssetBinIsOpen: () => true,
  useAssetBinItems: () => [
    {
      ref: { kind: 'asset', assetId: 'asset-1' },
      refKey: 'ASSET#asset-1',
      display: { name: 'Example asset', type: 'image' },
      addedAt: 1,
    },
  ],
  useActiveRunGroup: () => null,
  useAssetBinActions: () => actions,
}));
vi.mock('../hooks/useRunningRunGroupCount', () => ({
  useRunningRunGroupCount: () => 0,
}));
vi.mock('../api/runGroups', () => ({
  useRunGroupList: () => ({ data: undefined, hasNextPage: false, isFetchingNextPage: false }),
  useDismissRunGroup: () => ({ mutate: vi.fn() }),
  runGroupListItems: () => [],
  toActiveRunGroup: (g: unknown) => g,
  useRunnablePipelines: () => ({ data: undefined, isLoading: false, isError: false }),
  useCreateRunGroup: () => ({ mutate: vi.fn(), isPending: false }),
}));
vi.mock('@/features/collections/api', () => ({
  useCollections: () => ({ data: [], isLoading: false }),
  useBulkAddItemsToCollection: () => ({ mutateAsync: vi.fn() }),
}));
vi.mock('../components/PipelinePicker', () => ({
  PipelinePicker: () => <div>pipeline-picker</div>,
}));
vi.mock('../components/TriggerForm', () => ({ TriggerForm: () => null }));
vi.mock('../components/RunGroupProgress', () => ({ RunGroupProgress: () => null }));
vi.mock('@/shared/components/SlidePanel', () => ({
  SlidePanel: ({ children, footer }: { children: ReactNode; footer: ReactNode }) => (
    <div>
      {children}
      {footer}
    </div>
  ),
}));
vi.mock('@/config/design-system', () => {
  const Tooltip = ({ children }: { children: ReactNode }) => <>{children}</>;
  Tooltip.Trigger = ({ children }: { children: ReactNode }) => <>{children}</>;
  Tooltip.Content = ({ children }: { children: ReactNode }) => <>{children}</>;
  return {
    Button: ({ children, onPress }: { children: ReactNode; onPress: () => void }) => (
      <button onClick={onPress}>{children}</button>
    ),
    Tooltip,
  };
});
vi.mock('@/features/downloads', () => ({
  DownloadsActivity: () => null,
  useActiveDownloadCount: () => 0,
  useDownloads: () => ({ download: vi.fn(), canDownload: true, isStarting: false }),
}));
vi.mock('@/shared/components/ui/primitives', () => ({
  ToggleButton: ({ children }: { children: ReactNode }) => (
    <button type="button">{children}</button>
  ),
  Checkbox: ({ children }: { children: ReactNode }) => <label>{children}</label>,
  Spinner: () => null,
  toast: { success: vi.fn(), warning: vi.fn(), error: vi.fn() },
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/shared/dnd', () => ({
  TIMELINE_ASSET_DRAG_MIME: 'application/test',
  serializeTimelineAssetDrag: vi.fn(),
}));
vi.mock('@/utils/logger', () => ({ logger: { info: vi.fn(), error: vi.fn() } }));

import { AssetBinPanel } from './AssetBinPanel';

describe('AssetBinPanel identity handoff', () => {
  it('returns transient workflow UI to the bin before a new tenant paints', () => {
    const view = render(<AssetBinPanel />);
    fireEvent.click(screen.getByRole('button', { name: 'BIN.RUN_PIPELINE_COUNT' }));
    expect(screen.queryByText('pipeline-picker')).not.toBeNull();

    user = { id: 'user-1', tenantId: 'tenant-2' };
    view.rerender(<AssetBinPanel />);

    expect(screen.queryByText('pipeline-picker')).toBeNull();
    expect(setProfileId).toHaveBeenLastCalledWith('user-1', 'tenant-2');
  });
});
