/**
 * Workspace store tests.
 *
 * The single ephemeral-UI store: active tool, colour, playback position, active
 * segment, panel. Atomic selectors + one actions accessor; no server state.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import {
  DEFAULT_TOOL_COLOR,
  useActivePanel,
  useActiveSegmentId,
  useActiveTool,
  usePlaybackPositionMs,
  useToolColor,
  useWorkspaceActions,
  workspaceStore,
} from '../workspaceStore';

beforeEach(() => {
  workspaceStore.getState().actions.reset();
});

describe('workspaceStore', () => {
  it('starts with sane defaults', () => {
    const { result } = renderHook(() => ({
      tool: useActiveTool(),
      color: useToolColor(),
      pos: usePlaybackPositionMs(),
      seg: useActiveSegmentId(),
      panel: useActivePanel(),
    }));
    expect(result.current.tool).toBeNull();
    expect(result.current.color).toBe(DEFAULT_TOOL_COLOR);
    expect(result.current.pos).toBe(0);
    expect(result.current.seg).toBeNull();
    expect(result.current.panel).toBe('details');
  });

  it('sets and resets ephemeral state through the single actions accessor', () => {
    const { result: actions } = renderHook(() => useWorkspaceActions());
    const { result: state } = renderHook(() => ({
      tool: useActiveTool(),
      pos: usePlaybackPositionMs(),
      seg: useActiveSegmentId(),
    }));

    act(() => {
      actions.current.setActiveTool('rect');
      actions.current.setPlaybackPositionMs(1234);
      actions.current.setActiveSegmentId('seg-1');
    });
    expect(state.current.tool).toBe('rect');
    expect(state.current.pos).toBe(1234);
    expect(state.current.seg).toBe('seg-1');

    act(() => actions.current.reset());
    expect(state.current.tool).toBeNull();
    expect(state.current.pos).toBe(0);
    expect(state.current.seg).toBeNull();
  });

  it('one-way playback ingest updates only the position', () => {
    const { result: actions } = renderHook(() => useWorkspaceActions());
    const { result: pos } = renderHook(() => usePlaybackPositionMs());
    act(() => actions.current.setPlaybackPositionMs(500));
    expect(pos.current).toBe(500);
    act(() => actions.current.setPlaybackPositionMs(900));
    expect(pos.current).toBe(900);
  });
});
