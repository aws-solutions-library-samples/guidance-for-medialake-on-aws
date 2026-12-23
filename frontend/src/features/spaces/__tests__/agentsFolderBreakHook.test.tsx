/** Hostile tests for `useFolders`: a failed fresh read inside a write, and the next change. */
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { get, put, toastError } = vi.hoisted(() => ({
  get: vi.fn(),
  put: vi.fn(),
  toastError: vi.fn(),
}));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get, put } };
});
vi.mock('@/shared/components/ui/primitives', () => ({ toast: { error: toastError } }));

import { ApiError } from '@/shared/api';
import { useFolders } from '@/spaces/agents/src/useFolders';
import type { Folder } from '@/spaces/agents/src/sessionFolders';

const f = (id: string, name: string, chats: string[] = []): Folder => ({ id, name, chats });
const apiError = (status: number) =>
  new ApiError({ status, error: { code: 'X', message: 'x' } } as never);

const server = { value: { folders: [f('f-1', 'A')] } as unknown, failNextGet: false };

beforeEach(() => {
  server.value = { folders: [f('f-1', 'A')] };
  server.failNextGet = false;
  toastError.mockReset();
  get.mockReset();
  put.mockReset();
  get.mockImplementation(async () => {
    if (server.failNextGet) {
      server.failNextGet = false;
      throw apiError(500);
    }
    return { data: { key: 'folders', value: structuredClone(server.value) } };
  });
  put.mockImplementation(async (_p: string, body: { value: unknown }) => {
    server.value = structuredClone(body.value);
    return { data: {} };
  });
});

function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(() => useFolders('agents', { full: 'FULL', failed: 'FAILED' }), { wrapper });
}

describe('a blip on the read that starts a write', () => {
  it('does not leave the folders read-only: the next move still goes through', async () => {
    const hook = setup();
    await waitFor(() => expect(hook.result.current.ready).toBe(true));
    // One failed read inside the first write ("could not save, nothing changed").
    server.failNextGet = true;
    await act(async () => {
      const first = await hook.result.current.file('x', 'f-1');
      expect(first.ok).toBe(false);
    });
    expect(toastError).toHaveBeenCalledWith('FAILED');
    // The person tries again. The server is fine now. The move must be accepted.
    await act(async () => {
      const second = await hook.result.current.file('x', 'f-1');
      expect(second).toEqual({ ok: true, id: undefined });
    });
    expect(server.value).toEqual({ folders: [f('f-1', 'A', ['x'])] });
  });

  it('keeps `ready` true after the blip, so the menus stay enabled', async () => {
    const hook = setup();
    await waitFor(() => expect(hook.result.current.ready).toBe(true));
    server.failNextGet = true;
    await act(async () => {
      await hook.result.current.file('x', 'f-1');
    });
    expect(hook.result.current.ready).toBe(true);
  });
});
