/**
 * useBlockView — density drives the default, a block can override it, and what
 * React Flow reports about a proxy is translated back to the members.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { Edge, Node } from '@xyflow/react';
import type { ReactNode } from 'react';
import { useBlockView } from '../hooks/useBlockView';
import { useCanvasPreferencesActions } from '../store/canvasPreferencesStore';
import { useWorkflowStore } from '../store';
import { proxyHandleId, proxyNodeId } from '../utils/blockGrouping';

vi.mock('../api/blockHooks', () => ({
  useBlocks: () => ({ data: [{ blockId: 'async-align-words', name: 'Align words (async)' }] }),
}));

const member = (id: string, x: number): Node =>
  ({
    id,
    type: 'aiNode',
    position: { x, y: 100 },
    measured: { width: 200, height: 80 },
    data: {
      label: id,
      blockInstanceId: 'inst-1',
      sourceBlockId: 'async-align-words',
      config: {
        inputs: [{ id: 'in', kinds: ['data'] }],
        outputs: [{ id: 'out', kinds: ['data'] }],
      },
    },
  }) as Node;

const A = member('a', 400);
const B = member('b', 700);
const EDGES: Edge[] = [
  { id: 'ab', source: 'a', sourceHandle: 'out', target: 'b', targetHandle: 'in' },
];

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient();
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  localStorage.clear();
  const { result } = renderHook(() => useCanvasPreferencesActions());
  act(() => result.current.setDensity('comfortable'));
  useWorkflowStore.getState().actions.setNodes([A, B] as never);
  useWorkflowStore.getState().actions.setEdges(EDGES);
});

describe('density drives the default', () => {
  it('comfortable → blocks expanded (group box present, members visible)', () => {
    const { result } = renderHook(() => useBlockView([A, B], EDGES), { wrapper });
    expect(result.current.nodes.some((n) => n.type === 'blockGroup')).toBe(true);
    expect(result.current.nodes.filter((n) => n.hidden)).toHaveLength(0);
    expect(result.current.nodes.find((n) => n.type === 'blockGroup')?.data.name).toBe(
      'Align words (async)'
    );
  });

  it('compact → blocks collapsed into one proxy', () => {
    const prefs = renderHook(() => useCanvasPreferencesActions());
    act(() => prefs.result.current.setDensity('compact'));
    const { result } = renderHook(() => useBlockView([A, B], EDGES), { wrapper });
    expect(result.current.nodes.some((n) => n.type === 'blockProxy')).toBe(true);
    expect(result.current.nodes.filter((n) => n.hidden).map((n) => n.id)).toEqual(['a', 'b']);
  });
});

describe('a block can override the default, and density resets the override', () => {
  it('toggling under comfortable collapses just that block; flipping density expands it again', () => {
    const prefs = renderHook(() => useCanvasPreferencesActions());
    const { result } = renderHook(() => useBlockView([A, B], EDGES), { wrapper });

    act(() => result.current.toggle('inst-1'));
    expect(result.current.nodes.some((n) => n.type === 'blockProxy')).toBe(true);

    // Compact would collapse anyway; but the override was recorded under
    // comfortable, so it no longer applies — and flipping back to comfortable
    // shows the block expanded, not stuck collapsed.
    act(() => prefs.result.current.setDensity('compact'));
    expect(result.current.nodes.some((n) => n.type === 'blockProxy')).toBe(true);
    act(() => prefs.result.current.setDensity('comfortable'));
    expect(result.current.nodes.some((n) => n.type === 'blockGroup')).toBe(true);
  });
});

describe('translation back to the store', () => {
  it('a proxy drag moves every member by the same delta', () => {
    const prefs = renderHook(() => useCanvasPreferencesActions());
    act(() => prefs.result.current.setDensity('compact'));
    const { result } = renderHook(() => useBlockView([A, B], EDGES), { wrapper });
    const proxy = result.current.nodes.find((n) => n.type === 'blockProxy')!;

    const changes = result.current.translateNodeChanges([
      {
        type: 'position',
        id: proxy.id,
        position: { x: proxy.position.x + 50, y: proxy.position.y - 20 },
        dragging: true,
      },
    ]);

    expect(changes).toEqual([
      { type: 'position', id: 'a', position: { x: 450, y: 80 }, dragging: true },
      { type: 'position', id: 'b', position: { x: 750, y: 80 }, dragging: true },
    ]);
  });

  it('selecting the proxy selects the members', () => {
    const prefs = renderHook(() => useCanvasPreferencesActions());
    act(() => prefs.result.current.setDensity('compact'));
    const { result } = renderHook(() => useBlockView([A, B], EDGES), { wrapper });
    const changes = result.current.translateNodeChanges([
      { type: 'select', id: proxyNodeId('inst-1'), selected: true },
    ]);
    expect(changes).toEqual([
      { type: 'select', id: 'a', selected: true },
      { type: 'select', id: 'b', selected: true },
    ]);
  });

  it('changes for a derived node never reach the store; ordinary changes pass through', () => {
    const { result } = renderHook(() => useBlockView([A, B], EDGES), { wrapper });
    const group = result.current.nodes.find((n) => n.type === 'blockGroup')!;
    const changes = result.current.translateNodeChanges([
      { type: 'remove', id: group.id },
      { type: 'position', id: 'a', position: { x: 1, y: 1 } },
    ]);
    expect(changes).toEqual([{ type: 'position', id: 'a', position: { x: 1, y: 1 } }]);
  });

  it('keeps a derived node measurement itself, so React Flow will paint it', () => {
    // The store never learns about derived nodes, so if their `measured` were
    // dropped they would be rebuilt unmeasured every render and stay
    // `visibility: hidden` for ever — which is exactly what shipped first.
    const prefs = renderHook(() => useCanvasPreferencesActions());
    act(() => prefs.result.current.setDensity('compact'));
    const { result } = renderHook(() => useBlockView([A, B], EDGES), { wrapper });
    const proxy = result.current.nodes.find((n) => n.type === 'blockProxy')!;
    expect(proxy.measured).toBeUndefined();

    let passed: unknown[] = [];
    act(() => {
      passed = result.current.translateNodeChanges([
        { type: 'dimensions', id: proxy.id, dimensions: { width: 300, height: 120 } },
      ]);
    });
    expect(passed).toEqual([]);
    const again = result.current.nodes.find((n) => n.type === 'blockProxy')!;
    expect(again.measured).toEqual({ width: 300, height: 120 });
  });

  it('a group box carries its own size from the first render', () => {
    const { result } = renderHook(() => useBlockView([A, B], EDGES), { wrapper });
    const group = result.current.nodes.find((n) => n.type === 'blockGroup')!;
    expect(group.measured).toEqual({ width: group.data.width, height: group.data.height });
  });

  it('a connection made on a proxy handle lands on the member', () => {
    const { result } = renderHook(() => useBlockView([A, B], EDGES), { wrapper });
    const c = result.current.translateConnection({
      source: 'x',
      sourceHandle: 'out',
      target: proxyNodeId('inst-1'),
      targetHandle: proxyHandleId('a', 'in'),
    });
    expect(c).toEqual({ source: 'x', sourceHandle: 'out', target: 'a', targetHandle: 'in' });
  });
});
