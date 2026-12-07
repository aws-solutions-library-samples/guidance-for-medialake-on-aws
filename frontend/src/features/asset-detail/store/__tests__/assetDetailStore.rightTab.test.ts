/**
 * assetDetailStore — Right Tab State Tests
 *
 * Verifies the default active right tab (locked-axis IA), the
 * typed setter, and localStorage persistence of the selection.
 */

import { describe, it, expect, afterEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { useActiveRightTab, useAssetDetailActions } from '../assetDetailStore';
import { DEFAULT_RIGHT_PANEL_TAB } from '../../constants';

afterEach(() => {
  // Reset to the default so tests remain order-independent.
  const { result } = renderHook(() => useAssetDetailActions());
  act(() => result.current.setActiveRightTab(DEFAULT_RIGHT_PANEL_TAB));
});

describe('assetDetailStore — active right tab', () => {
  it('defaults to asset-metadata', () => {
    const { result } = renderHook(() => useActiveRightTab());
    expect(result.current).toBe('asset-metadata');
  });

  it('updates when setActiveRightTab is called', () => {
    const { result: actions } = renderHook(() => useAssetDetailActions());
    const { result: tab } = renderHook(() => useActiveRightTab());

    act(() => actions.current.setActiveRightTab('segment-metadata'));
    expect(tab.current).toBe('segment-metadata');
  });

  it('persists the selection to localStorage', () => {
    const { result: actions } = renderHook(() => useAssetDetailActions());

    act(() => actions.current.setActiveRightTab('entities'));

    const raw = localStorage.getItem('asset-detail-storage');
    expect(raw).toBeTruthy();
    expect(JSON.parse(raw as string).state.activeRightTab).toBe('entities');
  });
});
