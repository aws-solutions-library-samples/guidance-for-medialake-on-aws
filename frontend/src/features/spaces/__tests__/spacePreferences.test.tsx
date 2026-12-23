/**
 * `useSpacePreference` and `useSpacePreferences`: the paths they call, an absent item versus a
 * failed read, and the shell's last-used Space under the reserved id.
 */
import process from 'node:process';
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { get, put, del } = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn(), del: vi.fn() }));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get, put, delete: del } };
});

import { ApiError } from '@/shared/api';
import { SHELL_SPACE_ID } from '@/authorization/utils/spaceAccess';
import {
  readSpacePreferenceFresh,
  rememberLastSpace,
  useLastUsedSpace,
  useSpacePreference,
  useSpacePreferences,
} from '../preferences';

function apiError(status: number) {
  return new ApiError({
    status,
    error: { code: status === 404 ? 'NOT_FOUND' : 'INTERNAL_ERROR', message: 'x' },
  } as never);
}

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

beforeEach(() => {
  get.mockReset();
  put.mockReset();
  del.mockReset();
});

describe('useSpacePreference', () => {
  it('reads one item from its own path and unwraps the envelope', async () => {
    get.mockResolvedValue({ data: { spaceId: 'agents', key: 'tabs', value: { open: [1] } } });
    const { result } = renderHook(() => useSpacePreference<{ open: number[] }>('agents', 'tabs'), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(get).toHaveBeenCalledWith('me/spaces/agents/prefs/tabs', {
      expectedStatuses: [404],
    });
    expect(result.current.value).toEqual({ open: [1] });
    expect(result.current.exists).toBe(true);
    expect(result.current.isError).toBe(false);
  });

  it('an item that is not there is "absent", not an error', async () => {
    get.mockRejectedValue(apiError(404));
    const { result } = renderHook(() => useSpacePreference('agents', 'tabs'), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.value).toBeUndefined();
    expect(result.current.exists).toBe(false);
    expect(result.current.isError).toBe(false);
  });

  it('a value set to the empty string exists and is not read as absent', async () => {
    get.mockResolvedValue({ data: { spaceId: 'agents', key: 'tabs', value: '' } });
    const { result } = renderHook(() => useSpacePreference<string>('agents', 'tabs'), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.exists).toBe(true);
    expect(result.current.value).toBe('');
  });

  it('a failed read is an error, never an empty value', async () => {
    get.mockRejectedValue(apiError(500));
    const { result } = renderHook(() => useSpacePreference('agents', 'tabs'), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.error).toBeInstanceOf(ApiError);
    expect(result.current.value).toBeUndefined();
    expect(result.current.exists).toBe(false);
  });

  it('a network failure that is not an ApiError is an error too', async () => {
    get.mockRejectedValue(new TypeError('Failed to fetch'));
    const { result } = renderHook(() => useSpacePreference('agents', 'tabs'), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.isError).toBe(true));
  });

  it('writes with PUT and a value body, then shows the written value', async () => {
    get.mockRejectedValue(apiError(404));
    put.mockResolvedValue({ data: { spaceId: 'agents', key: 'tabs', value: 'new' } });
    const { result } = renderHook(() => useSpacePreference<string>('agents', 'tabs'), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    await act(async () => {
      await result.current.set('new');
    });
    expect(put).toHaveBeenCalledWith('me/spaces/agents/prefs/tabs', { value: 'new' });
    await waitFor(() => expect(result.current.value).toBe('new'));
  });

  it('a failed write rejects, so the caller sees it', async () => {
    get.mockRejectedValue(apiError(404));
    put.mockRejectedValue(apiError(413));
    const { result } = renderHook(() => useSpacePreference<string>('agents', 'tabs'), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    await expect(result.current.set('x')).rejects.toBeInstanceOf(ApiError);
  });

  it('deletes with DELETE, and an item already gone is not a failure', async () => {
    get.mockResolvedValue({ data: { spaceId: 'agents', key: 'tabs', value: 1 } });
    del.mockRejectedValue(apiError(404));
    const { result } = renderHook(() => useSpacePreference('agents', 'tabs'), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.exists).toBe(true));
    get.mockRejectedValue(apiError(404));
    await act(async () => {
      await result.current.remove();
    });
    expect(del).toHaveBeenCalledWith('me/spaces/agents/prefs/tabs', undefined, {
      expectedStatuses: [404],
    });
    await waitFor(() => expect(result.current.exists).toBe(false));
  });

  it('encodes the key in the path', async () => {
    get.mockRejectedValue(apiError(404));
    renderHook(() => useSpacePreference('agents', 'a b/c'), { wrapper: wrapper() });
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(get).toHaveBeenCalledWith('me/spaces/agents/prefs/a%20b%2Fc', {
      expectedStatuses: [404],
    });
  });

  it('keeps one cache entry per Space and key', async () => {
    get.mockImplementation(async (path: string) => ({ data: { value: path } }));
    const w = wrapper();
    const a = renderHook(() => useSpacePreference('agents', 'k'), { wrapper: w });
    const b = renderHook(() => useSpacePreference('other', 'k'), { wrapper: w });
    await waitFor(() => expect(a.result.current.value).toBe('me/spaces/agents/prefs/k'));
    await waitFor(() => expect(b.result.current.value).toBe('me/spaces/other/prefs/k'));
  });
});

describe('useSpacePreferences', () => {
  it('lists by prefix and follows the cursor to the last page', async () => {
    get
      .mockResolvedValueOnce({
        data: {
          items: [{ key: 's1', value: 1 }],
          pagination: { nextCursor: 'c1', hasMore: true },
        },
      })
      .mockResolvedValueOnce({
        data: {
          items: [{ key: 's2', value: 2 }],
          pagination: { nextCursor: null, hasMore: false },
        },
      });
    const { result } = renderHook(() => useSpacePreferences<number>('agents', 's'), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.items).toEqual([
      { key: 's1', value: 1 },
      { key: 's2', value: 2 },
    ]);
    expect(get).toHaveBeenNthCalledWith(1, 'me/spaces/agents/prefs?prefix=s&pageSize=100');
    expect(get).toHaveBeenNthCalledWith(
      2,
      'me/spaces/agents/prefs?prefix=s&pageSize=100&cursor=c1'
    );
  });

  it('a failed list is an error, not an empty list', async () => {
    get.mockRejectedValue(apiError(500));
    const { result } = renderHook(() => useSpacePreferences('agents'), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.items).toBeUndefined();
  });

  it('a failure on the second page is an error, not a short list', async () => {
    get
      .mockResolvedValueOnce({
        data: { items: [{ key: 'a', value: 1 }], pagination: { nextCursor: 'c', hasMore: true } },
      })
      .mockRejectedValueOnce(apiError(500));
    const { result } = renderHook(() => useSpacePreferences('agents'), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isError).toBe(true));
    expect(result.current.items).toBeUndefined();
  });
});

describe('the last-used Space', () => {
  it('is stored under the reserved id `shell`', async () => {
    get.mockRejectedValue(apiError(404));
    put.mockResolvedValue({ data: { value: 'agents' } });
    const { result } = renderHook(() => useLastUsedSpace(), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(SHELL_SPACE_ID).toBe('shell');
    expect(get).toHaveBeenCalledWith('me/spaces/shell/prefs/last-space', {
      expectedStatuses: [404],
    });
    await act(async () => {
      await result.current.set('agents');
    });
    expect(put).toHaveBeenCalledWith('me/spaces/shell/prefs/last-space', { value: 'agents' });
  });
});

describe("rememberLastSpace, the shell's own writer", () => {
  const PATH = 'me/spaces/shell/prefs/last-space';

  function setup() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrap = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    return { client, wrap };
  }

  it('writes the Space id as the value of `last-space` under the `shell` id', () => {
    put.mockResolvedValue({ data: { value: 'agents' } });
    rememberLastSpace(setup().client, 'agents');
    expect(put).toHaveBeenCalledTimes(1);
    expect(put).toHaveBeenCalledWith(PATH, { value: 'agents' });
  });

  it('updates the cached value at once, so the landing rule never reads the old Space (N2)', async () => {
    get.mockResolvedValue({ data: { value: 'library' } });
    put.mockResolvedValue({ data: { value: 'agents' } });
    const { client, wrap } = setup();
    const { result } = renderHook(() => useLastUsedSpace(), { wrapper: wrap });
    await waitFor(() => expect(result.current.value).toBe('library'));
    act(() => rememberLastSpace(client, 'agents'));
    await waitFor(() => expect(result.current.value).toBe('agents'));
    // No second read was needed to show it.
    expect(get).toHaveBeenCalledTimes(1);
  });

  it('keeps the new value when an older read finishes after it (N2)', async () => {
    let finishRead: (v: unknown) => void = () => undefined;
    get.mockReturnValue(new Promise((resolve) => (finishRead = resolve)));
    put.mockResolvedValue({ data: { value: 'agents' } });
    const { client, wrap } = setup();
    const { result } = renderHook(() => useLastUsedSpace(), { wrapper: wrap });
    act(() => rememberLastSpace(client, 'agents'));
    await act(async () => finishRead({ data: { value: 'library' } }));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(result.current.value).toBe('agents');
  });

  it('does not write again for the Space the cache already holds', () => {
    put.mockResolvedValue({});
    const { client } = setup();
    rememberLastSpace(client, 'agents');
    rememberLastSpace(client, 'agents');
    expect(put).toHaveBeenCalledTimes(1);
  });

  it('re-reads what the server holds when the write fails', async () => {
    get.mockResolvedValue({ data: { value: 'library' } });
    put.mockRejectedValue(apiError(500));
    const { client, wrap } = setup();
    const { result } = renderHook(() => useLastUsedSpace(), { wrapper: wrap });
    await waitFor(() => expect(result.current.value).toBe('library'));
    act(() => rememberLastSpace(client, 'agents'));
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(result.current.value).toBe('library'));
  });

  it('does not throw or leave a rejection behind when the write fails', async () => {
    put.mockRejectedValue(apiError(500));
    const unhandled = vi.fn();
    process.on('unhandledRejection', unhandled);
    expect(() => rememberLastSpace(setup().client, 'agents')).not.toThrow();
    await new Promise((resolve) => setTimeout(resolve, 20));
    process.off('unhandledRejection', unhandled);
    expect(unhandled).not.toHaveBeenCalled();
  });
});

describe('readSpacePreferenceFresh', () => {
  const client = () => new QueryClient({ defaultOptions: { queries: { retry: false } } });

  it('reads from the server even when the cache holds a fresh value, and updates the cache', async () => {
    const qc = client();
    get.mockResolvedValueOnce({ data: { key: 'folders', value: 'old' } });
    const { result } = renderHook(() => useSpacePreference<string>('agents', 'folders'), {
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={qc}>{children}</QueryClientProvider>
      ),
    });
    await waitFor(() => expect(result.current.value).toBe('old'));
    get.mockResolvedValueOnce({ data: { key: 'folders', value: 'new' } });
    const fresh = await readSpacePreferenceFresh<string>(qc, 'agents', 'folders');
    expect(fresh).toEqual({ exists: true, value: 'new' });
    expect(get).toHaveBeenCalledTimes(2);
    expect(get).toHaveBeenLastCalledWith('me/spaces/agents/prefs/folders', {
      expectedStatuses: [404],
    });
    await waitFor(() => expect(result.current.value).toBe('new'));
  });

  it('answers absent for 404 and rejects for any other failure', async () => {
    const qc = client();
    get.mockRejectedValueOnce(apiError(404));
    expect(await readSpacePreferenceFresh(qc, 'agents', 'folders')).toEqual({ exists: false });
    get.mockRejectedValueOnce(apiError(500));
    await expect(readSpacePreferenceFresh(qc, 'agents', 'folders')).rejects.toBeInstanceOf(
      ApiError
    );
  });
});

describe('a failed delete', () => {
  it('is an error for the caller; only 404 counts as done', async () => {
    get.mockResolvedValue({ data: { spaceId: 'agents', key: 'tabs', value: 1 } });
    del.mockRejectedValue(apiError(500));
    const { result } = renderHook(() => useSpacePreference('agents', 'tabs'), {
      wrapper: wrapper(),
    });
    await waitFor(() => expect(result.current.exists).toBe(true));
    await expect(result.current.remove()).rejects.toBeInstanceOf(ApiError);
    expect(result.current.exists).toBe(true);
  });
});
