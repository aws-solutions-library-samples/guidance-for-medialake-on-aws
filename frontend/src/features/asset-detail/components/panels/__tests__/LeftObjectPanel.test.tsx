import React from 'react';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  requestTransition: vi.fn(async (transition: () => void) => {
    transition();
    return true;
  }),
}));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/shared/components/panel', () => ({
  TabbedSidePanel: ({
    tabs,
    onTabChange,
  }: {
    tabs: Array<{ id: string; render: () => React.ReactNode }>;
    onTabChange: (id: string) => void;
  }) => (
    <div>
      {tabs.map((tab) => (
        <button key={tab.id} type="button" onClick={() => onTabChange(tab.id)}>
          {tab.id}
        </button>
      ))}
      {tabs.find((tab) => tab.id === 'files')?.render()}
    </div>
  ),
}));
vi.mock('@/features/pipelines', () => ({
  AssetPipelinesTab: () => null,
  ExecutionDetail: () => null,
  useAssetExecutions: () => ({ data: [], refetch: () => Promise.resolve() }),
  useExecutionWebSocket: () => ({
    isConnected: true,
    status: 'live',
    refetching: false,
    showPausedIndicator: false,
  }),
}));
vi.mock('@/shared/components/ui/primitives', () => ({
  Dialog: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('../../metadata/ProducedRepProvenance', () => ({ ProducedRepProvenance: () => null }));
vi.mock('../../metadata/ProvenanceLine', () => ({ ProvenanceLine: () => null }));
vi.mock('../embedded/EmbeddedTab', () => ({ EmbeddedTab: () => null }));
vi.mock('../related/RelatedTab', () => ({ RelatedTab: () => null }));
vi.mock('../files/FilesTab', () => ({
  FilesTab: ({ onOpenPipelines }: { onOpenPipelines: () => void }) => (
    <button type="button" onClick={onOpenPipelines}>
      open pipelines
    </button>
  ),
}));
vi.mock('../files/deck-utils', () => ({
  inPlayerRepresentationId: () => null,
  displayPurpose: () => '',
  humanizePurpose: () => '',
}));
vi.mock('../../../api/playback', () => ({ useAssetPlayback: () => ({ data: undefined }) }));
vi.mock('../../../store/assetDetailStore', () => ({
  useLeftPanelOpen: () => true,
  useLeftPanelWidth: () => 320,
  useActiveLeftTab: () => 'files',
  useAssetFocus: () => null,
  usePlaybackSelection: () => null,
  useAssetDetailActions: () => ({
    toggleLeftPanel: vi.fn(),
    setLeftPanelWidth: vi.fn(),
    setActiveLeftTab: vi.fn(),
  }),
}));
vi.mock('../../../context/SegmentEditorGuardContext', () => ({
  useSegmentEditorGuard: () => ({
    requestTransition: mocks.requestTransition,
    isDirty: false,
    setDirty: vi.fn(),
  }),
}));

import { LeftObjectPanel } from '../LeftObjectPanel';
import type { Asset } from '../../../types';

const asset = { assetId: 'asset-1', type: 'video', representations: [] } as unknown as Asset;

afterEach(() => {
  cleanup();
  mocks.requestTransition.mockClear();
});

describe('LeftObjectPanel route-aware tab changes', () => {
  it('guards tab-bar and Files-to-Pipelines transitions before changing route state', async () => {
    const onTabChange = vi.fn();
    render(<LeftObjectPanel asset={asset} onTabChange={onTabChange} />);

    await userEvent.click(screen.getByRole('button', { name: 'embedded' }));
    expect(mocks.requestTransition).toHaveBeenCalledOnce();
    expect(onTabChange).toHaveBeenLastCalledWith('embedded');

    await userEvent.click(screen.getByRole('button', { name: 'open pipelines' }));
    expect(mocks.requestTransition).toHaveBeenCalledTimes(2);
    expect(onTabChange).toHaveBeenLastCalledWith('pipelines');
  });
});
