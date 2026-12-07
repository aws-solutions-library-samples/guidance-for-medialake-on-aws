/**
 * The Activity side's run list, from the server (`GET pipelines/run-groups`): paging,
 * a launch showing at once, dismiss removing the row (and restoring it on failure),
 * and the running count read from each row's batch state.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const get = vi.fn();
const post = vi.fn();
vi.mock('@/shared/api', () => ({
  api: { get: (...a: unknown[]) => get(...a), post: (...a: unknown[]) => post(...a) },
}));

import {
  runGroupListItems,
  toActiveRunGroup,
  useCreateRunGroup,
  useDismissRunGroup,
  useRunGroupList,
} from './runGroups';
import { useRunningRunGroupCount } from '../hooks/useRunningRunGroupCount';
import type { RunGroupListItem } from '../types';

const row = (n: number, batchState = 'open'): RunGroupListItem => ({
  runGroupId: `rg-${n}`,
  pipelineId: 'p-1',
  pipelineName: 'Social-Reframe',
  totalSubjects: n,
  createdAt: `2026-11-10T03:00:0${n}.000000Z`,
  batchState,
  terminalCount: 0,
  settledAt: null,
});

function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return { client, wrapper };
}

function useAll() {
  const list = useRunGroupList();
  return {
    list,
    items: runGroupListItems(list.data),
    dismiss: useDismissRunGroup(),
    create: useCreateRunGroup(),
  };
}

describe('the server run list', () => {
  beforeEach(() => {
    get.mockReset();
    post.mockReset();
  });

  it('reads page one at 10, then the next page by cursor', async () => {
    get
      .mockResolvedValueOnce({ data: { items: [row(3), row(2)], nextCursor: 'c1' } })
      .mockResolvedValueOnce({ data: { items: [row(1)], nextCursor: null } });
    const { wrapper } = setup();
    const { result } = renderHook(useAll, { wrapper });
    await waitFor(() => expect(result.current.items).toHaveLength(2));
    expect(get).toHaveBeenLastCalledWith('pipelines/run-groups', {
      searchParams: { limit: 10 },
    });
    expect(result.current.list.hasNextPage).toBe(true);
    await act(async () => {
      await result.current.list.fetchNextPage();
    });
    await waitFor(() =>
      expect(result.current.items.map((g) => g.runGroupId)).toEqual(['rg-3', 'rg-2', 'rg-1'])
    );
    expect(get).toHaveBeenLastCalledWith('pipelines/run-groups', {
      searchParams: { limit: 10, cursor: 'c1' },
    });
    expect(result.current.list.hasNextPage).toBe(false);
  });

  it('dismiss removes the row at once and calls the server', async () => {
    get.mockResolvedValue({ data: { items: [row(2), row(1)], nextCursor: null } });
    post.mockResolvedValue({ data: { runGroupId: 'rg-2', dismissed: true } });
    const { wrapper } = setup();
    const { result } = renderHook(useAll, { wrapper });
    await waitFor(() => expect(result.current.items).toHaveLength(2));
    get.mockResolvedValue({ data: { items: [row(1)], nextCursor: null } });
    act(() => result.current.dismiss.mutate('rg-2'));
    await waitFor(() => expect(result.current.items.map((g) => g.runGroupId)).toEqual(['rg-1']));
    expect(post).toHaveBeenCalledWith('pipelines/run-groups/rg-2/dismiss');
  });

  it('a refused dismiss puts the row back', async () => {
    get.mockResolvedValue({ data: { items: [row(2), row(1)], nextCursor: null } });
    post.mockRejectedValue(new Error('nope'));
    const { wrapper } = setup();
    const { result } = renderHook(useAll, { wrapper });
    await waitFor(() => expect(result.current.items).toHaveLength(2));
    act(() => result.current.dismiss.mutate('rg-2'));
    await waitFor(() => expect(result.current.dismiss.isError).toBe(true));
    expect(result.current.items.map((g) => g.runGroupId)).toEqual(['rg-2', 'rg-1']);
  });

  it('a launch heads the list before the server re-read', async () => {
    get.mockResolvedValueOnce({ data: { items: [row(1, 'succeeded')], nextCursor: null } });
    const { wrapper } = setup();
    const { result } = renderHook(useAll, { wrapper });
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    // The re-read after the launch never answers here: what shows is the prepended row.
    get.mockReturnValue(new Promise(() => {}));
    post.mockResolvedValue({
      data: {
        runGroupId: 'rg-new',
        pipelineId: 'p-1',
        pipelineName: 'Social-Reframe',
        environmentId: 'production',
        totalSubjects: 2,
        subjects: [],
        createdAt: '2026-11-10T04:00:00.000000Z',
      },
    });
    await act(async () => {
      await result.current.create.mutateAsync({
        pipelineId: 'p-1',
        environmentId: 'production',
        subjects: [],
        triggerFormValues: {},
      } as never);
    });
    await waitFor(() =>
      expect(result.current.items.map((g) => g.runGroupId)).toEqual(['rg-new', 'rg-1'])
    );
    expect(result.current.items[0]?.batchState).toBe('open');
  });
});

describe('list rows', () => {
  it('count as running while their batch is open', () => {
    expect(useRunningRunGroupCount([row(1), row(2, 'succeeded'), row(3, 'failed'), row(4)])).toBe(
      2
    );
  });

  it('become the progress panel’s run group, with the launch time in ms', () => {
    expect(toActiveRunGroup(row(1))).toEqual({
      runGroupId: 'rg-1',
      pipelineId: 'p-1',
      pipelineName: 'Social-Reframe',
      totalSubjects: 1,
      startedAt: Date.parse('2026-11-10T03:00:01.000000Z'),
    });
  });

  it('are not repeated when a group lands on two pages', () => {
    const data = {
      pages: [
        { items: [row(2), row(1)], nextCursor: 'c' },
        { items: [row(1)], nextCursor: null },
      ],
      pageParams: [null, 'c'],
    };
    expect(runGroupListItems(data).map((g) => g.runGroupId)).toEqual(['rg-2', 'rg-1']);
  });
});
