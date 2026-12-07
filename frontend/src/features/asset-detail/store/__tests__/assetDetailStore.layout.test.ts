/**
 * assetDetailStore — applying a layout preset, from code-review findings.
 *
 * Theater must not discard a dragged width. It states no width opinion, so the
 * store has to leave the existing ones in place — it used to write `defaultWidth`
 * over them, so reopening a panel snapped to 320 instead of restoring the size
 * the reader had chosen, the opposite of what the code claimed.
 *
 * Driven through the exported selector hooks rather than the raw store, which the
 * panel-store convention keeps private. The rehydration rule is covered in
 * layout-presets.test.ts, against the pure helper the store's `merge` calls.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import {
  useAssetDetailActions,
  useLayoutPreset,
  useLeftPanelOpen,
  useLeftPanelWidth,
  useRightPanelOpen,
  useRightPanelWidth,
} from '../assetDetailStore';

const readLayout = () => ({
  leftOpen: renderHook(() => useLeftPanelOpen()).result.current,
  rightOpen: renderHook(() => useRightPanelOpen()).result.current,
  leftWidth: renderHook(() => useLeftPanelWidth()).result.current,
  rightWidth: renderHook(() => useRightPanelWidth()).result.current,
  preset: renderHook(() => useLayoutPreset()).result.current,
});

describe('assetDetailStore — applying a layout preset', () => {
  beforeEach(() => {
    const { result } = renderHook(() => useAssetDetailActions());
    act(() => {
      result.current.setLeftPanelWidth(420);
      result.current.setRightPanelWidth(460);
    });
  });

  it('theater hides both panels without resizing them', () => {
    const { result: actions } = renderHook(() => useAssetDetailActions());

    act(() => actions.current.applyLayoutPreset('theater', 1626));

    const layout = readLayout();
    expect(layout.leftOpen).toBe(false);
    expect(layout.rightOpen).toBe(false);
    // The dragged widths survive, so reopening restores them.
    expect(layout.leftWidth).toBe(420);
    expect(layout.rightWidth).toBe(460);
    expect(layout.preset).toBe('theater');
  });

  it('metadata does resize, because that preset is about size', () => {
    const { result: actions } = renderHook(() => useAssetDetailActions());

    act(() => actions.current.applyLayoutPreset('metadata', 1626));

    const layout = readLayout();
    expect(layout.leftOpen).toBe(false);
    expect(layout.rightOpen).toBe(true);
    expect(layout.rightWidth).not.toBe(460);
    expect(layout.preset).toBe('metadata');
  });

  it('records the intent even before the row has been measured', () => {
    const { result: actions } = renderHook(() => useAssetDetailActions());

    act(() => actions.current.applyLayoutPreset('metadata', 0));

    // reflowLayoutPreset settles the width once a measurement arrives; the label
    // must already be recorded or the reflow has nothing to act on.
    const layout = readLayout();
    expect(layout.preset).toBe('metadata');
    expect(layout.rightWidth).toBe(460);
  });
});
