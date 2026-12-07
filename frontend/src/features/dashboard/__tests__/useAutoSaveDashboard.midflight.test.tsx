/**
 * useAutoSaveDashboard — edits made while a save is in flight.
 *
 * Regression: `performSave` captured the draft at the start of the request and,
 * on success, wrote that SNAPSHOT back with `replaceDraft`. A drag that landed
 * during the PUT was therefore (1) refused by the in-flight guard with nothing
 * rescheduled and (2) visibly snapped back when the stale snapshot overwrote
 * the live draft — after which the stale layout was saved again.
 */

import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';

const putMock = vi.hoisted(() => vi.fn());
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, put: putMock, post: vi.fn(), get: vi.fn() } };
});
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('../api/hooks', () => ({
  useActiveDashboard: () => ({
    data: { dashboardId: 'd-1', source: 'user', version: 1, widgets: [], layouts: {} },
  }),
}));

import { useAutoSaveDashboard } from '../hooks/useAutoSaveDashboard';
import { useDashboardStore } from '../store/dashboardStore';

const layoutsV = (y: number) => {
  const item = { i: 'w1', x: 0, y, w: 2, h: 2 };
  return { lg: [item], md: [item], sm: [item] };
};

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

describe('useAutoSaveDashboard mid-flight edits', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    putMock.mockReset();
    useDashboardStore.getState().actions.enterEditMode({
      dashboardId: 'd-1',
      widgets: [{ id: 'w1', type: 'favorites', config: {} }],
      layouts: layoutsV(0),
      version: 1,
    });
  });

  afterEach(() => {
    useDashboardStore.getState().actions.exitEditMode();
    vi.useRealTimers();
  });

  it('keeps and persists a layout change made while the previous save was in flight', async () => {
    let resolveFirst!: (value: unknown) => void;
    putMock
      .mockImplementationOnce(() => new Promise((resolve) => (resolveFirst = resolve)))
      .mockImplementationOnce(async (_path: string, body: { version: number }) => ({
        data: { dashboardId: 'd-1', version: body.version + 1 },
      }));

    renderHook(() => useAutoSaveDashboard(), { wrapper });
    const { actions } = useDashboardStore.getState();

    // First edit → debounced save starts.
    act(() => actions.updateDraftLayouts(layoutsV(1)));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600);
    });
    expect(putMock).toHaveBeenCalledTimes(1);
    expect(putMock.mock.calls[0][1].layouts).toEqual(layoutsV(1));

    // Second edit while the PUT is still pending.
    act(() => actions.updateDraftLayouts(layoutsV(2)));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600);
    });
    // The in-flight guard must not have started a parallel request.
    expect(putMock).toHaveBeenCalledTimes(1);

    // First save completes.
    await act(async () => {
      resolveFirst({ data: { dashboardId: 'd-1', version: 2 } });
      await Promise.resolve();
    });

    // The live draft keeps the newer layout (it used to snap back to y=1)…
    expect(useDashboardStore.getState().draft?.layouts).toEqual(layoutsV(2));

    // …and that layout is persisted against the version the first save returned.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(putMock).toHaveBeenCalledTimes(2);
    expect(putMock.mock.calls[1][1]).toMatchObject({ layouts: layoutsV(2), version: 2 });
    expect(useDashboardStore.getState().saveStatus).toBe('saved');
    expect(useDashboardStore.getState().draft?.version).toBe(3);
  });

  it('does not re-save when nothing changed during the request', async () => {
    putMock.mockResolvedValue({ data: { dashboardId: 'd-1', version: 2 } });
    renderHook(() => useAutoSaveDashboard(), { wrapper });
    const { actions } = useDashboardStore.getState();

    act(() => actions.updateDraftLayouts(layoutsV(1)));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600);
    });

    expect(putMock).toHaveBeenCalledTimes(1);
    expect(useDashboardStore.getState().saveStatus).toBe('saved');
    expect(useDashboardStore.getState().draft?.version).toBe(2);
  });
});
