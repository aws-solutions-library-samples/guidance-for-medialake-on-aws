/**
 * assetDetailStore — ephemeral marker selection.
 *
 * The selection is the handoff between the two marker-bar surfaces: the player
 * owns the click, the Segment Metadata tab owns the editor, and they are in
 * different subtrees so neither can pass the other a prop.
 *
 * Two properties are pinned here because they are the ones that would fail
 * SILENTLY — with a stale selection the editor opens on a row the current asset
 * does not have, and the user's next save carries that row's id:
 *
 * 1. **Asset scoping is structural.** `useSelectedMarker(assetId)` returns null on
 *    a mismatch. The clear paths do run, but a selection that merely happens to be
 *    cleared in time is a race.
 * 2. **Never persisted.** A `segmentId` in localStorage would survive a reload and
 *    reopen an editor from a previous session.
 */

import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import {
  useAssetDetailActions,
  useSelectedMarker,
  type MarkerSelection,
} from '../assetDetailStore';

const ASSET = 'ast-1';

function selection(over: Partial<MarkerSelection> = {}): MarkerSelection {
  return {
    assetId: ASSET,
    barId: 'bar-a',
    segmentId: 'seg-1',
    startMs: 13_000,
    origin: 'timeline',
    ...over,
  };
}

function actions() {
  return renderHook(() => useAssetDetailActions()).result;
}

beforeEach(() => {
  const a = actions();
  act(() => a.current.clearMarkerSelection());
  localStorage.clear();
});

afterEach(() => {
  const a = actions();
  act(() => a.current.clearMarkerSelection());
});

describe('marker selection', () => {
  it('starts empty', () => {
    const { result } = renderHook(() => useSelectedMarker(ASSET));
    expect(result.current).toBeNull();
  });

  it('records the clicked marker', () => {
    const a = actions();
    const { result } = renderHook(() => useSelectedMarker(ASSET));

    act(() => a.current.toggleMarkerSelection(selection()));

    expect(result.current).toEqual({
      assetId: ASSET,
      barId: 'bar-a',
      segmentId: 'seg-1',
      startMs: 13_000,
      origin: 'timeline',
    });
  });

  it('panel selection stays set when the same row is activated again', () => {
    const a = actions();
    const { result } = renderHook(() => useSelectedMarker(ASSET));
    const panelSelection = selection({ origin: 'panel' });

    act(() => a.current.setMarkerSelection(panelSelection));
    act(() => a.current.setMarkerSelection(panelSelection));

    expect(result.current).toEqual(panelSelection);
  });

  it('re-selecting the SAME marker clears it', () => {
    // The player's click is the only way in, so without a toggle a marker could
    // be opened from the timeline but not closed there.
    const a = actions();
    const { result } = renderHook(() => useSelectedMarker(ASSET));

    act(() => a.current.toggleMarkerSelection(selection()));
    act(() => a.current.toggleMarkerSelection(selection()));

    expect(result.current).toBeNull();
  });

  it('moves to a different marker on the same bar', () => {
    const a = actions();
    const { result } = renderHook(() => useSelectedMarker(ASSET));

    act(() => a.current.toggleMarkerSelection(selection()));
    act(() => a.current.toggleMarkerSelection(selection({ segmentId: 'seg-2', startMs: 20_000 })));

    expect(result.current).toMatchObject({ segmentId: 'seg-2', startMs: 20_000 });
  });

  it('treats the same segment id on a DIFFERENT bar as a different marker', () => {
    // A namespace's production and candidate bars carry the same rows. Selecting
    // one then the other is a real move — collapsing them would make the second
    // click clear the first bar's selection instead of following the user.
    const a = actions();
    const { result } = renderHook(() => useSelectedMarker(ASSET));

    act(() => a.current.toggleMarkerSelection(selection({ barId: 'bar-a' })));
    act(() => a.current.toggleMarkerSelection(selection({ barId: 'bar-b' })));

    expect(result.current).toMatchObject({ barId: 'bar-b', segmentId: 'seg-1' });
  });

  it('clears explicitly', () => {
    const a = actions();
    const { result } = renderHook(() => useSelectedMarker(ASSET));

    act(() => a.current.toggleMarkerSelection(selection()));
    act(() => a.current.clearMarkerSelection());

    expect(result.current).toBeNull();
  });

  it('is invisible to another asset even if the clear did not run', () => {
    // The property that makes staleness structural rather than a race.
    const a = actions();
    const { result } = renderHook(() => useSelectedMarker('ast-2'));

    act(() => a.current.toggleMarkerSelection(selection()));

    expect(result.current).toBeNull();
  });

  it('is invisible while the asset id is still undefined', () => {
    // First render of a detail page: an undefined asset must not match a
    // selection left over from the previous one.
    const a = actions();
    const { result } = renderHook(() => useSelectedMarker(undefined));

    act(() => a.current.toggleMarkerSelection(selection()));

    expect(result.current).toBeNull();
  });

  it('is NEVER persisted', () => {
    const a = actions();
    act(() => a.current.toggleMarkerSelection(selection()));

    const raw = localStorage.getItem('asset-detail-storage');
    // The store persists panel state, so there IS a record — it just must not
    // contain the selection.
    expect(raw ?? '').not.toContain('seg-1');
    expect(JSON.parse(raw ?? '{"state":{}}').state.selectedMarker).toBeUndefined();
  });
});
