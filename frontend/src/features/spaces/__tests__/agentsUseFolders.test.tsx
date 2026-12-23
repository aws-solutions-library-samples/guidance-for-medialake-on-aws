/**
 * `useFolders`: the stored `folders` item with show-at-once, roll back on a refused save, a fresh
 * read before each write, bad saved data, and tenant-safe writes.
 */
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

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
import {
  beginTenantChange,
  drainInFlightWork,
  hasInFlightWork,
  noteSessionTenant,
} from '@/shared/utils/inFlightWork';
import { useFolders } from '@/spaces/agents/src/useFolders';
import type { Folder } from '@/spaces/agents/src/sessionFolders';

const MESSAGES = { full: 'FULL', failed: 'FAILED' };
const f = (id: string, name: string, chats: string[] = []): Folder => ({ id, name, chats });

function apiError(status: number) {
  return new ApiError({
    status,
    error: { code: status === 404 ? 'NOT_FOUND' : 'INTERNAL_ERROR', message: 'x' },
  } as never);
}

/** A tiny server: one item, `folders`. `gate` holds a PUT until the test lets it go. */
const server: {
  value: unknown;
  exists: boolean;
  readFails: boolean;
  putError: Error | null;
  putErrors: Array<Error | null>;
  gates: Array<() => void>;
  hold: boolean;
} = {
  value: undefined,
  exists: false,
  readFails: false,
  putError: null,
  putErrors: [],
  gates: [],
  hold: false,
};

beforeEach(() => {
  server.value = undefined;
  server.exists = false;
  server.readFails = false;
  server.putError = null;
  server.putErrors = [];
  server.gates = [];
  server.hold = false;
  toastError.mockReset();
  get.mockReset();
  put.mockReset();
  get.mockImplementation(async () => {
    if (server.readFails) throw apiError(500);
    if (!server.exists) throw apiError(404);
    return { data: { key: 'folders', value: server.value } };
  });
  put.mockImplementation(async (_path: string, body: { value: unknown }) => {
    if (server.hold) await new Promise<void>((resolve) => server.gates.push(resolve));
    const failure = server.putErrors.length ? server.putErrors.shift()! : server.putError;
    if (failure) throw failure;
    server.value = body.value;
    server.exists = true;
    return { data: { key: 'folders', value: body.value } };
  });
});

afterEach(() => {
  // Let any gated write finish so no test leaves work in the registry.
  server.gates.forEach((go) => go());
});

function setup() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(() => useFolders('agents', MESSAGES), { wrapper });
}

const seed = (folders: Folder[]) => {
  server.value = { folders };
  server.exists = true;
};
const putValues = () => put.mock.calls.map((call) => (call[1] as { value: unknown }).value);

async function ready(folders?: Folder[]) {
  if (folders) seed(folders);
  const hook = setup();
  await waitFor(() => expect(hook.result.current.ready).toBe(true));
  return hook;
}

describe('useFolders: reading', () => {
  it('shows the stored folders, and an absent item as no folders', async () => {
    const hook = await ready([f('f-1', 'Launch', ['a'])]);
    expect(hook.result.current.folders).toEqual([f('f-1', 'Launch', ['a'])]);
    server.exists = false;
    server.value = undefined;
    const none = await ready();
    expect(none.result.current.folders).toEqual([]);
    expect(none.result.current.unreadable).toBe(false);
  });

  it('writes nothing when the read failed', async () => {
    server.readFails = true;
    const hook = setup();
    await waitFor(() => expect(get).toHaveBeenCalled());
    await waitFor(() => expect(hook.result.current.ready).toBe(false));
    let result;
    await act(async () => {
      result = await hook.result.current.create('A');
    });
    expect(result).toEqual({ ok: false, error: 'not-ready' });
    expect(put).not.toHaveBeenCalled();
  });

  it('bad saved data: no folders, no write, and one start over that writes an empty set', async () => {
    server.value = 'junk';
    server.exists = true;
    const hook = setup();
    await waitFor(() => expect(hook.result.current.unreadable).toBe(true));
    expect(hook.result.current.folders).toEqual([]);
    expect(hook.result.current.ready).toBe(false);
    let refused;
    await act(async () => {
      refused = await hook.result.current.file('a', null);
    });
    expect(refused).toEqual({ ok: false, error: 'not-ready' });
    expect(put).not.toHaveBeenCalled();
    await act(async () => {
      await hook.result.current.startOver();
    });
    expect(putValues()).toEqual([{ folders: [] }]);
    await waitFor(() => expect(hook.result.current.unreadable).toBe(false));
    expect(hook.result.current.ready).toBe(true);
  });
});

describe('useFolders: show at once, roll back', () => {
  it('shows a move before the server answers, then keeps it when accepted', async () => {
    const hook = await ready([f('f-1', 'A')]);
    server.hold = true;
    let done!: Promise<unknown>;
    act(() => {
      done = hook.result.current.file('a', 'f-1');
    });
    expect(hook.result.current.folders).toEqual([f('f-1', 'A', ['a'])]);
    await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
    server.hold = false;
    await act(async () => {
      server.gates.forEach((go) => go());
      await done;
    });
    expect(hook.result.current.folders).toEqual([f('f-1', 'A', ['a'])]);
    expect(putValues()).toEqual([{ folders: [f('f-1', 'A', ['a'])] }]);
  });

  it('a refused write goes back and says so', async () => {
    const hook = await ready([f('f-1', 'A')]);
    server.putError = apiError(500);
    await act(async () => {
      const result = await hook.result.current.file('a', 'f-1');
      expect(result).toEqual({ ok: false, error: 'save-failed' });
    });
    expect(hook.result.current.folders).toEqual([f('f-1', 'A')]);
    expect(toastError).toHaveBeenCalledWith('FAILED');
  });

  it('a 409 or 413 says the folders are full', async () => {
    const hook = await ready([f('f-1', 'A')]);
    server.putError = apiError(409);
    await act(async () => {
      await hook.result.current.file('a', 'f-1');
    });
    expect(toastError).toHaveBeenLastCalledWith('FULL');
    server.putError = apiError(413);
    await act(async () => {
      await hook.result.current.file('a', 'f-1');
    });
    expect(toastError).toHaveBeenLastCalledWith('FULL');
    expect(hook.result.current.folders).toEqual([f('f-1', 'A')]);
  });

  it('two quick writes go in order; a refusal of the first keeps the second', async () => {
    const hook = await ready([f('f-1', 'A'), f('f-2', 'B')]);
    server.putErrors = [apiError(500), null];
    server.hold = true;
    let first!: Promise<unknown>;
    let second!: Promise<unknown>;
    act(() => {
      first = hook.result.current.file('x', 'f-1');
      second = hook.result.current.file('y', 'f-2');
    });
    expect(hook.result.current.folders).toEqual([f('f-1', 'A', ['x']), f('f-2', 'B', ['y'])]);
    await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
    await act(async () => {
      server.gates.shift()!();
      await first;
    });
    // The first was refused: x is back out, y (still waiting) stays on screen.
    expect(hook.result.current.folders).toEqual([f('f-1', 'A'), f('f-2', 'B', ['y'])]);
    await waitFor(() => expect(put).toHaveBeenCalledTimes(2));
    server.hold = false;
    await act(async () => {
      server.gates.shift()!();
      await second;
    });
    expect(putValues()).toEqual([
      { folders: [f('f-1', 'A', ['x']), f('f-2', 'B')] },
      { folders: [f('f-1', 'A'), f('f-2', 'B', ['y'])] },
    ]);
    expect(hook.result.current.folders).toEqual([f('f-1', 'A'), f('f-2', 'B', ['y'])]);
  });

  it('two quick moves of two conversations both end up stored', async () => {
    const hook = await ready([f('f-1', 'A')]);
    await act(async () => {
      await Promise.all([
        hook.result.current.file('x', 'f-1'),
        hook.result.current.file('y', 'f-1'),
      ]);
    });
    expect(server.value).toEqual({ folders: [f('f-1', 'A', ['x', 'y'])] });
  });

  it('reads the item fresh before each write and applies the change to it', async () => {
    const hook = await ready([f('f-1', 'A')]);
    // Another tab added a folder after this one read.
    seed([f('f-9', 'Other tab'), f('f-1', 'A')]);
    await act(async () => {
      await hook.result.current.file('x', 'f-1');
    });
    expect(server.value).toEqual({ folders: [f('f-9', 'Other tab'), f('f-1', 'A', ['x'])] });
    expect(hook.result.current.folders).toEqual([f('f-9', 'Other tab'), f('f-1', 'A', ['x'])]);
  });

  it('a fresh item that went bad is not written over', async () => {
    const hook = await ready([f('f-1', 'A')]);
    server.value = 'junk';
    await act(async () => {
      const result = await hook.result.current.file('x', 'f-1');
      expect(result.ok).toBe(false);
    });
    expect(put).not.toHaveBeenCalled();
    expect(server.value).toBe('junk');
    await waitFor(() => expect(hook.result.current.unreadable).toBe(true));
  });

  it('a folder that vanished from the fresh item is a refused save, not a lost conversation', async () => {
    const hook = await ready([f('f-1', 'A')]);
    seed([]);
    await act(async () => {
      const result = await hook.result.current.file('x', 'f-1');
      expect(result.ok).toBe(false);
    });
    expect(put).not.toHaveBeenCalled();
    expect(toastError).toHaveBeenCalledWith('FAILED');
  });
});

describe('useFolders: changes', () => {
  it('creates a folder at the front, with a conversation filed in it, in one write', async () => {
    const hook = await ready([f('f-1', 'A', ['x'])]);
    let result: unknown;
    await act(async () => {
      result = await hook.result.current.create(' Launch ', 'x');
    });
    expect(result).toMatchObject({ ok: true });
    const stored = (server.value as { folders: Folder[] }).folders;
    expect(stored.map((x) => [x.name, x.chats])).toEqual([
      ['Launch', ['x']],
      ['A', []],
    ]);
    expect(put).toHaveBeenCalledTimes(1);
  });

  it('refuses a duplicate name at once, with no write', async () => {
    const hook = await ready([f('f-1', 'Launch')]);
    await act(async () => {
      expect(await hook.result.current.create('launch')).toEqual({
        ok: false,
        error: 'name-duplicate',
      });
      expect(await hook.result.current.rename('f-1', '')).toEqual({
        ok: false,
        error: 'name-empty',
      });
    });
    expect(put).not.toHaveBeenCalled();
    expect(toastError).not.toHaveBeenCalled();
  });

  it('renames, moves a folder up and down, deletes a folder', async () => {
    const hook = await ready([f('f-1', 'A', ['x']), f('f-2', 'B')]);
    await act(async () => {
      await hook.result.current.rename('f-1', 'Alpha');
      await hook.result.current.shift('f-2', -1);
    });
    expect((server.value as { folders: Folder[] }).folders.map((x) => x.name)).toEqual([
      'B',
      'Alpha',
    ]);
    await act(async () => {
      await hook.result.current.shift('f-2', 1);
      await hook.result.current.remove('f-1');
    });
    expect(server.value).toEqual({ folders: [f('f-2', 'B')] });
  });

  it('at the caps it says full and removes nothing', async () => {
    const twenty = Array.from({ length: 20 }, (_, i) => f(`f-${i}`, `F${i}`));
    const hook = await ready(twenty);
    await act(async () => {
      expect(await hook.result.current.create('One more')).toEqual({
        ok: false,
        error: 'max-folders',
      });
    });
    expect(toastError).toHaveBeenCalledWith('FULL');
    expect(put).not.toHaveBeenCalled();
    expect(hook.result.current.folders).toHaveLength(20);
  });

  it('files a conversation while the session list is empty or not loaded', async () => {
    const hook = await ready([f('f-1', 'A', ['older'])]);
    await act(async () => {
      await hook.result.current.file('just-started', 'f-1');
    });
    expect(server.value).toEqual({ folders: [f('f-1', 'A', ['older', 'just-started'])] });
  });

  it('prune drops a deleted conversation, and writes nothing for one in no folder', async () => {
    const hook = await ready([f('f-1', 'A', ['x'])]);
    await act(async () => {
      await hook.result.current.prune('nobody');
    });
    expect(put).not.toHaveBeenCalled();
    await act(async () => {
      await hook.result.current.prune('x');
    });
    expect(server.value).toEqual({ folders: [f('f-1', 'A')] });
  });

  it('a write keeps every id it does not know', async () => {
    const hook = await ready([f('f-1', 'A', ['gone', 'x'])]);
    await act(async () => {
      await hook.result.current.file('fresh', 'f-1');
      await hook.result.current.create('B');
    });
    const stored = (server.value as { folders: Folder[] }).folders;
    expect(stored.find((x) => x.id === 'f-1')!.chats).toEqual(['gone', 'x', 'fresh']);
  });
});

describe('useFolders: tenant', () => {
  it('registers a queued write as in-flight work, so a tenant switch waits for it', async () => {
    const hook = await ready([f('f-1', 'A')]);
    expect(hasInFlightWork()).toBe(false);
    server.hold = true;
    let done!: Promise<unknown>;
    act(() => {
      done = hook.result.current.file('x', 'f-1');
    });
    expect(hasInFlightWork()).toBe(true);
    const drained = drainInFlightWork(2000);
    server.hold = false;
    await act(async () => {
      await waitFor(() => expect(put).toHaveBeenCalled());
      server.gates.forEach((go) => go());
      await done;
    });
    expect(await drained).toBe(true);
    expect(hasInFlightWork()).toBe(false);
  });

  it('a write still queued when the tenant changes is dropped, never sent', async () => {
    const hook = await ready([f('f-1', 'A')]);
    server.hold = true;
    let first!: Promise<unknown>;
    let second!: Promise<unknown>;
    act(() => {
      first = hook.result.current.file('x', 'f-1');
      second = hook.result.current.file('y', 'f-1');
    });
    await waitFor(() => expect(put).toHaveBeenCalledTimes(1));
    // The switch runs, the session then carries another tenant, the switch ends.
    const end = beginTenantChange('tenant-1');
    noteSessionTenant('tenant-2');
    end();
    server.hold = false;
    await act(async () => {
      server.gates.forEach((go) => go());
      await Promise.all([first, second]);
    });
    expect(put).toHaveBeenCalledTimes(1);
    expect(get).toHaveBeenCalled();
  });

  it('starts no write while a tenant switch runs', async () => {
    const hook = await ready([f('f-1', 'A')]);
    const end = beginTenantChange('tenant-1');
    let result;
    await act(async () => {
      result = await hook.result.current.file('x', 'f-1');
    });
    end();
    expect(result).toEqual({ ok: false, error: 'not-ready' });
    expect(put).not.toHaveBeenCalled();
  });
});
