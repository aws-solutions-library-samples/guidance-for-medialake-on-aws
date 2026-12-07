import { act, renderHook } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import {
  useActivityFocusId,
  useAssetBinActions,
  useAssetBinIsOpen,
  useAssetBinView,
} from './assetBinStore';

function useView() {
  return {
    isOpen: useAssetBinIsOpen(),
    view: useAssetBinView(),
    focus: useActivityFocusId(),
    actions: useAssetBinActions(),
  };
}

describe('asset bin view state (Bin | Activity)', () => {
  it('showActivity opens the panel on Activity and rings a job; Bin clears the ring', () => {
    const { result } = renderHook(useView);
    expect(result.current).toMatchObject({ isOpen: false, view: 'bin', focus: null });
    act(() => result.current.actions.showActivity('job-1'));
    expect(result.current).toMatchObject({ isOpen: true, view: 'activity', focus: 'job-1' });
    act(() => result.current.actions.setView('bin'));
    expect(result.current).toMatchObject({ isOpen: true, view: 'bin', focus: null });
    act(() => result.current.actions.showActivity());
    expect(result.current).toMatchObject({ view: 'activity', focus: null });
  });

  it('never persists the view (only bin profiles are saved)', () => {
    const { result } = renderHook(useView);
    act(() => result.current.actions.showActivity('job-2'));
    const saved = Object.values(localStorage).join('');
    expect(saved).not.toContain('job-2');
    expect(saved).not.toContain('"view"');
  });
});
