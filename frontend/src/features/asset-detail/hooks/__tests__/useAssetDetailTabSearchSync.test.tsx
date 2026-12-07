import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  activeLeftTab: vi.fn<() => 'files' | 'embedded' | 'pipelines' | 'related'>(() => 'files'),
  activeRightTab: vi.fn<
    () => 'asset-metadata' | 'entities' | 'segment-metadata' | 'comments-reviews'
  >(() => 'asset-metadata'),
  actions: {
    setActiveLeftTab: vi.fn(),
    setActiveRightTab: vi.fn(),
    setLeftPanelOpen: vi.fn(),
    setRightPanelOpen: vi.fn(),
  },
}));

vi.mock('../../store/assetDetailStore', () => ({
  useActiveLeftTab: () => mocks.activeLeftTab(),
  useActiveRightTab: () => mocks.activeRightTab(),
  useAssetDetailActions: () => mocks.actions,
}));

import { useAssetDetailTabSearchSync } from '../useAssetDetailTabSearchSync';
import type { LeftPanelTabId, RightPanelTabId } from '../../constants';

type HookProps = {
  assetId?: string;
  assetType?: 'video' | 'image';
  leftTab?: LeftPanelTabId;
  rightTab?: RightPanelTabId;
  hasRepresentationFocus?: boolean;
  searchConsumed?: boolean;
};

beforeEach(() => {
  vi.clearAllMocks();
  mocks.activeLeftTab.mockReturnValue('files');
  mocks.activeRightTab.mockReturnValue('asset-metadata');
});

describe('useAssetDetailTabSearchSync', () => {
  it('opens direct-link tabs and gives the right side precedence when both are named', () => {
    const setActivePanel = vi.fn();
    const onSearchChange = vi.fn();

    renderHook(() =>
      useAssetDetailTabSearchSync({
        assetId: 'asset-1',
        assetType: 'video',
        leftTab: 'pipelines',
        rightTab: 'comments-reviews',
        hasRepresentationFocus: false,
        setActivePanel,
        onSearchChange,
      })
    );

    expect(mocks.actions.setActiveLeftTab).toHaveBeenCalledWith('pipelines');
    expect(mocks.actions.setActiveRightTab).toHaveBeenCalledWith('comments-reviews');
    expect(mocks.actions.setLeftPanelOpen).toHaveBeenCalledWith(true);
    expect(mocks.actions.setRightPanelOpen).toHaveBeenCalledWith(true);
    expect(setActivePanel).toHaveBeenCalledWith('right');
    expect(onSearchChange).toHaveBeenCalledWith({}, { replace: true, consumed: true });
  });

  it('does not reopen persisted-closed panels when a consumed URL reloads', () => {
    renderHook(() =>
      useAssetDetailTabSearchSync({
        assetId: 'asset-1',
        assetType: 'video',
        leftTab: 'files',
        rightTab: 'asset-metadata',
        hasRepresentationFocus: false,
        searchConsumed: true,
        setActivePanel: vi.fn(),
        onSearchChange: vi.fn(),
      })
    );

    expect(mocks.actions.setLeftPanelOpen).not.toHaveBeenCalled();
    expect(mocks.actions.setRightPanelOpen).not.toHaveBeenCalled();
  });

  it('reconciles consumed Back or Forward tabs without reopening a collapsed panel', () => {
    const setActivePanel = vi.fn();
    const { rerender } = renderHook(
      ({ leftTab, rightTab }: HookProps) =>
        useAssetDetailTabSearchSync({
          assetId: 'asset-1',
          assetType: 'video',
          leftTab,
          rightTab,
          hasRepresentationFocus: false,
          searchConsumed: true,
          setActivePanel,
          onSearchChange: vi.fn(),
        }),
      { initialProps: { leftTab: 'files', rightTab: 'asset-metadata' } as HookProps }
    );
    vi.clearAllMocks();

    rerender({ leftTab: 'related', rightTab: 'asset-metadata' });

    expect(mocks.actions.setActiveLeftTab).toHaveBeenCalledWith('related');
    expect(setActivePanel).toHaveBeenCalledWith('left');
    expect(mocks.actions.setLeftPanelOpen).not.toHaveBeenCalled();
  });

  it('lets an explicit left tab override the legacy representation focus', () => {
    const setActivePanel = vi.fn();

    renderHook(() =>
      useAssetDetailTabSearchSync({
        assetId: 'asset-1',
        assetType: 'video',
        leftTab: 'related',
        rightTab: 'entities',
        hasRepresentationFocus: true,
        setActivePanel,
      })
    );

    expect(mocks.actions.setActiveLeftTab).toHaveBeenCalledWith('related');
  });

  it('canonicalizes missing params without reopening persisted closed panels', () => {
    mocks.activeLeftTab.mockReturnValue('embedded');
    mocks.activeRightTab.mockReturnValue('segment-metadata');
    const onSearchChange = vi.fn();
    const setActivePanel = vi.fn();
    const { rerender } = renderHook(
      ({ leftTab, rightTab }: HookProps) =>
        useAssetDetailTabSearchSync({
          assetId: 'asset-1',
          assetType: 'image',
          leftTab,
          rightTab,
          hasRepresentationFocus: false,
          setActivePanel,
          onSearchChange,
        }),
      { initialProps: {} as HookProps }
    );

    expect(onSearchChange).toHaveBeenCalledWith(
      { leftTab: 'embedded', rightTab: 'asset-metadata' },
      { replace: true, consumed: true }
    );
    expect(mocks.actions.setLeftPanelOpen).not.toHaveBeenCalled();
    expect(mocks.actions.setRightPanelOpen).not.toHaveBeenCalled();

    rerender({ leftTab: 'embedded', rightTab: 'asset-metadata' });
    expect(mocks.actions.setActiveRightTab).not.toHaveBeenCalled();
    expect(mocks.actions.setLeftPanelOpen).not.toHaveBeenCalled();
    expect(mocks.actions.setRightPanelOpen).not.toHaveBeenCalled();
  });

  it('canonicalizes an unsupported explicit segment tab on non-timed media', () => {
    const onSearchChange = vi.fn();

    renderHook(() =>
      useAssetDetailTabSearchSync({
        assetId: 'asset-1',
        assetType: 'image',
        leftTab: 'files',
        rightTab: 'segment-metadata',
        hasRepresentationFocus: false,
        setActivePanel: vi.fn(),
        onSearchChange,
      })
    );

    expect(mocks.actions.setActiveRightTab).not.toHaveBeenCalledWith('segment-metadata');
    expect(onSearchChange).toHaveBeenCalledWith(
      { leftTab: 'files', rightTab: 'asset-metadata' },
      { replace: true, consumed: true }
    );
  });

  it('foregrounds whichever side changed during Back or Forward navigation', () => {
    const setActivePanel = vi.fn();
    const { rerender } = renderHook(
      ({ leftTab, rightTab }: HookProps) =>
        useAssetDetailTabSearchSync({
          assetId: 'asset-1',
          assetType: 'video',
          leftTab,
          rightTab,
          hasRepresentationFocus: false,
          setActivePanel,
        }),
      { initialProps: { leftTab: 'files', rightTab: 'entities' } as HookProps }
    );
    setActivePanel.mockClear();
    mocks.actions.setLeftPanelOpen.mockClear();
    mocks.actions.setRightPanelOpen.mockClear();

    rerender({ leftTab: 'related', rightTab: 'entities' });
    expect(setActivePanel).toHaveBeenLastCalledWith('left');
    expect(mocks.actions.setLeftPanelOpen).toHaveBeenCalledWith(true);
    expect(mocks.actions.setRightPanelOpen).not.toHaveBeenCalled();

    mocks.actions.setLeftPanelOpen.mockClear();
    mocks.actions.setRightPanelOpen.mockClear();
    rerender({ leftTab: 'related', rightTab: 'comments-reviews' });
    expect(setActivePanel).toHaveBeenLastCalledWith('right');
    expect(mocks.actions.setLeftPanelOpen).not.toHaveBeenCalled();
    expect(mocks.actions.setRightPanelOpen).toHaveBeenCalledWith(true);
  });

  it('lets the URL land before applying route-backed user tab selections', () => {
    const setActivePanel = vi.fn();
    const onSearchChange = vi.fn();
    const { result, rerender } = renderHook(
      ({ leftTab, rightTab }: HookProps) =>
        useAssetDetailTabSearchSync({
          assetId: 'asset-1',
          assetType: 'video',
          leftTab,
          rightTab,
          hasRepresentationFocus: false,
          setActivePanel,
          onSearchChange,
        }),
      { initialProps: { leftTab: 'files', rightTab: 'asset-metadata' } as HookProps }
    );
    vi.clearAllMocks();

    act(() => result.current.selectLeftTab('pipelines'));
    expect(onSearchChange).toHaveBeenCalledWith({ leftTab: 'pipelines' });
    expect(mocks.actions.setActiveLeftTab).not.toHaveBeenCalled();

    rerender({ leftTab: 'pipelines', rightTab: 'asset-metadata' });
    expect(mocks.actions.setActiveLeftTab).toHaveBeenCalledWith('pipelines');
    expect(mocks.actions.setLeftPanelOpen).toHaveBeenCalledWith(true);
    expect(setActivePanel).toHaveBeenCalledWith('left');

    vi.clearAllMocks();
    act(() => result.current.selectRightTab('segment-metadata'));
    expect(onSearchChange).toHaveBeenCalledWith({ rightTab: 'segment-metadata' });
    expect(mocks.actions.setActiveRightTab).not.toHaveBeenCalled();

    rerender({ leftTab: 'pipelines', rightTab: 'segment-metadata' });
    expect(mocks.actions.setActiveRightTab).toHaveBeenCalledWith('segment-metadata');
    expect(mocks.actions.setRightPanelOpen).toHaveBeenCalledWith(true);
    expect(setActivePanel).toHaveBeenCalledWith('right');
  });

  it('updates Zustand directly for consumers without route search ownership', () => {
    const setActivePanel = vi.fn();
    const { result } = renderHook(() =>
      useAssetDetailTabSearchSync({
        assetId: 'asset-1',
        assetType: 'video',
        hasRepresentationFocus: false,
        setActivePanel,
      })
    );
    vi.clearAllMocks();

    act(() => result.current.selectLeftTab('related'));
    expect(mocks.actions.setActiveLeftTab).toHaveBeenCalledWith('related');
    expect(mocks.actions.setLeftPanelOpen).toHaveBeenCalledWith(true);
    expect(setActivePanel).toHaveBeenCalledWith('left');
  });
});
