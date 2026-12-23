/**
 * The place recorder (design rules 1 to 6): which addresses it saves, when it writes, what it
 * leaves out, and when it drops a write. The real router (memory history), the real preference
 * writer, the real in-flight registry and the real Space-load flag (`spaceLoads`, ended through
 * `loadOnce`) run; the API and the registry are stubbed.
 */
import { StrictMode, useEffect, useState } from 'react';
import { act, render } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { UserContext } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';
import { beginTenantChange, hasInFlightWork, noteSessionTenant } from '@/shared/utils/inFlightWork';

const { put } = vi.hoisted(() => ({ put: vi.fn() }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, put } };
});
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
const log = vi.hoisted(() => ({ warn: vi.fn() }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: log.warn, error: vi.fn() },
}));
/** When `held` is a promise, the registry's manifest waits for it (a manifest that is slow). */
const manifestGate = vi.hoisted(() => ({ held: null as Promise<unknown> | null }));
vi.mock('../registry', () => {
  const names: Record<string, string> = {
    agents: 'Agents',
    console: 'Console',
    library: 'Library',
  };
  return {
    spaceRegistry: {
      ids: () => Object.keys(names),
      has: (id: string) => id in names,
      manifest: async (id: string) => {
        if (manifestGate.held) await manifestGate.held;
        return { id, name: names[id] };
      },
    },
  };
});

import { loadOnce, resetSpaceLoads } from '../spaceLoads';
import type { SpaceRegistry } from '../registry';
import {
  PLACE_LOAD_WAIT_MS,
  PLACE_MANIFEST_TIMEOUT_MS,
  PLACE_PAUSE_MS,
  PLACE_WRITE_TIMEOUT_MS,
  usePlaceRecorder,
} from '../usePlaceRecorder';
import { PLACE_DROPPED_KEYS, PLACE_ITEM_MAX_BYTES, PLACE_TITLE_MAX } from '../places';
import { setSpaceTitle } from '../placeTitle';

const KEY = (id: string) => `me/spaces/shell/prefs/${encodeURIComponent(`where:${id}`)}`;

function Recorder() {
  usePlaceRecorder();
  return null;
}

const ALL_SCOPES = ['*:*'];
let router: ReturnType<typeof makeRouter>;
let setUser: (user: MediaLakeUser | null) => void;

function makeRouter(path: string) {
  const root = createRootRoute({ component: Harness });
  const any = createRoute({ getParentRoute: () => root, path: '$', component: () => null });
  return createRouter({
    routeTree: root.addChildren([any]),
    history: createMemoryHistory({ initialEntries: [path] }),
  });
}

const userOf = (scopes: string[], tenantId = 't1', userId = 'u1'): MediaLakeUser => ({
  userId,
  tenantId,
  email: 'u@example.com',
  scopes,
});

let current: MediaLakeUser | null = userOf(ALL_SCOPES);
const client = () => new QueryClient({ defaultOptions: { queries: { retry: false } } });
let queryClient = client();

function Harness() {
  const [user, set] = useState<MediaLakeUser | null>(current);
  useEffect(() => {
    setUser = (next) => {
      current = next;
      set(next);
    };
  }, []);
  return (
    <QueryClientProvider client={queryClient}>
      <UserContext.Provider value={user}>
        <Recorder />
      </UserContext.Provider>
    </QueryClientProvider>
  );
}

/** Space code loads that a test holds open, or makes fail, by Space id. */
const codeGate: Record<string, Promise<void> | undefined> = {};
const codeFails = new Set<string>();
const codeRegistry = {
  load: async (id: string) => {
    await codeGate[id];
    if (codeFails.has(id)) throw new Error('chunk failed');
    return { manifest: { id }, locales: {} };
  },
} as unknown as SpaceRegistry;
/** Start the real load of a Space's code, as the Space route does. */
const loadCode = (id: string) => loadOnce(codeRegistry, id).catch(() => undefined);

async function start(path: string, scopes = ALL_SCOPES, openLoaded = ['library', 'agents']) {
  resetSpaceLoads();
  await Promise.all(openLoaded.map(loadCode));
  current = userOf(scopes);
  router = makeRouter(path);
  render(<RouterProvider router={router} />);
  await act(async () => {
    await router.load();
  });
}

const go = (href: string) =>
  act(async () => {
    router.history.push(href);
    await vi.advanceTimersByTimeAsync(0);
  });
const wait = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
const valueOf = (call: number) => put.mock.calls[call][1].value;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] });
  vi.setSystemTime(new Date('2026-12-16T21:00:00Z'));
  put.mockReset();
  put.mockResolvedValue({});
  manifestGate.held = null;
  log.warn.mockReset();
  queryClient = client();
});
afterEach(() => {
  for (const id of Object.keys(codeGate)) delete codeGate[id];
  codeFails.clear();
  setSpaceTitle('library', undefined);
  vi.useRealTimers();
});

describe('rule 5: when it writes', () => {
  it('waits for a pause, then writes the settled address once', async () => {
    await start('/s/library/search?q=harbor');
    await wait(PLACE_PAUSE_MS - 1);
    expect(put).not.toHaveBeenCalled();
    await wait(2);
    expect(put).toHaveBeenCalledTimes(1);
    expect(put.mock.calls[0][0]).toBe(KEY('library'));
    const { at, ...rest } = valueOf(0);
    expect(rest).toEqual({
      path: '/s/library/search',
      search: '?q=harbor',
      title: 'Library · SPACES.PAGE_SEARCH · “harbor”',
    });
    // The browser's clock at the time of the write, not the time of the move.
    expect(at).toBe(new Date('2026-12-16T21:00:00Z').getTime() + PLACE_PAUSE_MS);
  });

  it('a burst of moves writes the last address once', async () => {
    await start('/s/library/search?q=a');
    for (const q of ['ab', 'abc', 'abcd']) {
      await go(`/s/library/search?q=${q}`);
      await wait(200);
    }
    expect(put).not.toHaveBeenCalled();
    await wait(PLACE_PAUSE_MS);
    expect(put).toHaveBeenCalledTimes(1);
    expect(valueOf(0).search).toBe('?q=abcd');
  });

  it('typing does not write per key press', async () => {
    await start('/s/library/search');
    let typed = '';
    for (let i = 0; i < 30; i += 1) {
      typed += 'x';
      await go(`/s/library/search?q=${typed}`);
      await wait(50);
    }
    expect(put).not.toHaveBeenCalled();
    await wait(PLACE_PAUSE_MS);
    expect(put).toHaveBeenCalledTimes(1);
    expect(valueOf(0).search).toBe(`?q=${typed}`);
  });

  it('leaving the Space inside the pause still writes the last address, at once', async () => {
    await start('/s/library/search?q=harbor');
    await wait(300);
    await go('/spaces');
    expect(put).toHaveBeenCalledTimes(1);
    expect(put.mock.calls[0][0]).toBe(KEY('library'));
    expect(valueOf(0).search).toBe('?q=harbor');
    await wait(PLACE_PAUSE_MS * 2);
    expect(put).toHaveBeenCalledTimes(1);
  });

  it('moving to another Space saves the first at once and the second after its pause', async () => {
    await start('/s/library/search?q=a');
    await go('/s/agents/chat1');
    expect(put.mock.calls.map((c) => c[0])).toEqual([KEY('library')]);
    await wait(PLACE_PAUSE_MS);
    expect(put.mock.calls.map((c) => c[0])).toEqual([KEY('library'), KEY('agents')]);
    expect(valueOf(1).path).toBe('/s/agents/chat1');
  });

  it('moving inside one Space does not flush early', async () => {
    await start('/s/library/search?q=a');
    await go('/s/library/assets');
    expect(put).not.toHaveBeenCalled();
    await wait(PLACE_PAUSE_MS);
    expect(put).toHaveBeenCalledTimes(1);
    expect(valueOf(0).path).toBe('/s/library/assets');
  });
});

describe('rule 1: which addresses are saved', () => {
  it.each([
    '/spaces',
    '/spaces?view=sessions',
    '/me',
    '/help/setup',
    '/chat/abc',
    '/oauth/callback?code=x',
  ])('saves nothing at %s, even after a long pause', async (path) => {
    await start(path);
    await wait(PLACE_PAUSE_MS * 3);
    expect(put).not.toHaveBeenCalled();
  });

  it('never saves /s/console/*', async () => {
    await start('/s/console/home', ALL_SCOPES, ['console']);
    await wait(PLACE_PAUSE_MS * 2);
    await go('/spaces');
    expect(put).not.toHaveBeenCalled();
  });

  it('saves Console as one item at its root address', async () => {
    await start('/search?q=flood', ALL_SCOPES, []);
    await wait(PLACE_PAUSE_MS);
    expect(put.mock.calls[0][0]).toBe(KEY('console'));
    expect(valueOf(0).path).toBe('/search');
    expect(valueOf(0).title).toBe('Console · SPACES.PAGE_SEARCH · “flood”');
    await go('/assets/a1');
    await wait(PLACE_PAUSE_MS);
    expect(put.mock.calls.map((c) => c[0])).toEqual([KEY('console'), KEY('console')]);
    expect(valueOf(1).path).toBe('/assets/a1');
  });
});

/** Hold a Space's code load open; the returned function lets it end. */
function holdCode(id: string): () => void {
  let release!: () => void;
  codeGate[id] = new Promise<void>((resolve) => (release = resolve));
  return release;
}
/** Let the load end and the writes after it run. */
const endLoad = async (release: () => void) => {
  release();
  await wait(0);
};

describe('rule 2: a Space whose code loads late still saves the place the user is at', () => {
  it('saves once when the load ends after the pause', async () => {
    const release = holdCode('library');
    await start('/s/library/search?q=slow', ALL_SCOPES, ['agents']);
    void loadCode('library');
    await wait(PLACE_PAUSE_MS + 2000);
    expect(put).not.toHaveBeenCalled();
    await endLoad(release);
    expect(put).toHaveBeenCalledTimes(1);
    expect(valueOf(0).path).toBe('/s/library/search');
    await wait(PLACE_LOAD_WAIT_MS * 2);
    expect(put).toHaveBeenCalledTimes(1);
  });

  it('saves once when the load ends just before the pause is over', async () => {
    const release = holdCode('library');
    await start('/s/library/search?q=near', ALL_SCOPES, ['agents']);
    void loadCode('library');
    await wait(PLACE_PAUSE_MS - 100);
    await endLoad(release);
    expect(put).not.toHaveBeenCalled();
    await wait(200);
    expect(put).toHaveBeenCalledTimes(1);
  });

  it('saves nothing when the load fails', async () => {
    const release = holdCode('library');
    codeFails.add('library');
    await start('/s/library/search?q=bad', ALL_SCOPES, ['agents']);
    void loadCode('library');
    await wait(PLACE_PAUSE_MS + 100);
    await endLoad(release);
    await wait(PLACE_LOAD_WAIT_MS * 2);
    expect(put).not.toHaveBeenCalled();
  });

  it('saves only the newer place when the user moves on before the load ends', async () => {
    const release = holdCode('library');
    await start('/s/library/search?q=first', ALL_SCOPES, ['agents']);
    void loadCode('library');
    await wait(PLACE_PAUSE_MS + 100);
    await go('/s/library/search?q=second');
    await wait(PLACE_PAUSE_MS + 100);
    await endLoad(release);
    expect(put).toHaveBeenCalledTimes(1);
    expect(valueOf(0).search).toBe('?q=second');
  });

  it('saves the place of a Space the user left before its code loaded, if the load ends in time', async () => {
    const release = holdCode('library');
    await start('/s/library/search?q=gone', ALL_SCOPES, ['agents']);
    void loadCode('library');
    await go('/spaces');
    expect(put).not.toHaveBeenCalled();
    await wait(PLACE_LOAD_WAIT_MS - 1000);
    await endLoad(release);
    expect(put).toHaveBeenCalledTimes(1);
    expect(valueOf(0).path).toBe('/s/library/search');
  });

  it('gives up on a Space whose code has not loaded after PLACE_LOAD_WAIT_MS', async () => {
    const release = holdCode('library');
    await start('/s/library/search?q=never', ALL_SCOPES, ['agents']);
    void loadCode('library');
    await wait(PLACE_PAUSE_MS);
    await wait(PLACE_LOAD_WAIT_MS + 1);
    await endLoad(release);
    expect(put).not.toHaveBeenCalled();
  });

  it('drops the waiting save when a tenant switch has run before the load ends', async () => {
    const release = holdCode('library');
    await start('/s/library/search?q=t', ALL_SCOPES, ['agents']);
    void loadCode('library');
    await wait(PLACE_PAUSE_MS + 100);
    const end = beginTenantChange('t1');
    noteSessionTenant('t2');
    end();
    await endLoad(release);
    expect(put).not.toHaveBeenCalled();
  });

  it('drops the waiting save when the user signs out before the load ends', async () => {
    const release = holdCode('library');
    await start('/s/library/search?q=o', ALL_SCOPES, ['agents']);
    void loadCode('library');
    await wait(PLACE_PAUSE_MS + 100);
    await act(async () => setUser(null));
    await endLoad(release);
    expect(put).not.toHaveBeenCalled();
  });

  it('does not wait for Console, which has no Space code', async () => {
    await start('/search?q=flood', ALL_SCOPES, []);
    await wait(PLACE_PAUSE_MS + 10);
    expect(put).toHaveBeenCalledTimes(1);
    expect(put.mock.calls[0][0]).toBe(KEY('console'));
  });

  it('two Spaces loading at once: each saves its own place when its own load ends', async () => {
    const lib = holdCode('library');
    const ag = holdCode('agents');
    await start('/s/library/search?q=a', ALL_SCOPES, []);
    void loadCode('library');
    void loadCode('agents');
    await wait(PLACE_PAUSE_MS + 100);
    await go('/s/agents/chat-1');
    await endLoad(ag);
    expect(put).not.toHaveBeenCalled();
    await endLoad(lib);
    expect(put).toHaveBeenCalledTimes(1);
    expect(valueOf(0).path).toBe('/s/library/search');
    await wait(PLACE_PAUSE_MS + 100);
    expect(put).toHaveBeenCalledTimes(2);
    expect(valueOf(1).path).toBe('/s/agents/chat-1');
  });
});

/** Mount a recorder for `userId` at `path`; the returned function unmounts it. */
async function mountAs(path: string, userId: string, strict = false) {
  current = userOf(ALL_SCOPES, 't1', userId);
  router = makeRouter(path);
  const tree = <RouterProvider router={router} />;
  const view = render(strict ? <StrictMode>{tree}</StrictMode> : tree);
  await act(async () => {
    await router.load();
  });
  return view.unmount;
}

describe('rule 2 and 5: nothing is sent once the recorder has unmounted', () => {
  it("another user mounts inside the wait: the first user's place is not saved", async () => {
    const release = holdCode('library');
    resetSpaceLoads();
    await loadCode('agents');
    const unmount = await mountAs('/s/library/search?q=secretA', 'u1');
    void loadCode('library');
    await wait(PLACE_PAUSE_MS + 100);
    unmount();
    await mountAs('/spaces', 'u2');
    await endLoad(release);
    await wait(PLACE_LOAD_WAIT_MS);
    expect(put).not.toHaveBeenCalled();
  });

  it('the same user after unmount: the waiting place is dropped too', async () => {
    const release = holdCode('library');
    resetSpaceLoads();
    await loadCode('agents');
    const unmount = await mountAs('/s/library/search?q=same', 'u1');
    void loadCode('library');
    await wait(PLACE_PAUSE_MS + 100);
    unmount();
    await endLoad(release);
    await wait(PLACE_LOAD_WAIT_MS);
    expect(put).not.toHaveBeenCalled();
  });

  it('a write waiting for the manifest at unmount is not sent', async () => {
    let openManifest!: () => void;
    manifestGate.held = new Promise<void>((resolve) => (openManifest = resolve));
    resetSpaceLoads();
    await loadCode('library');
    const unmount = await mountAs('/s/library/search?q=m', 'u1');
    await wait(PLACE_PAUSE_MS + 100);
    unmount();
    await mountAs('/spaces', 'u2');
    openManifest();
    await wait(PLACE_MANIFEST_TIMEOUT_MS);
    expect(put).not.toHaveBeenCalled();
  });

  it('a write queued behind a slow one at unmount is not sent either', async () => {
    let openManifest!: () => void;
    manifestGate.held = new Promise<void>((resolve) => (openManifest = resolve));
    resetSpaceLoads();
    await Promise.all([loadCode('library'), loadCode('agents')]);
    const unmount = await mountAs('/s/library/search?q=a', 'u1');
    await go('/s/agents/chat1');
    await wait(PLACE_PAUSE_MS + 100);
    unmount();
    openManifest();
    await wait(PLACE_MANIFEST_TIMEOUT_MS + 100);
    expect(put).not.toHaveBeenCalled();
  });

  it('mount, cleanup, mount in a row (StrictMode) still saves an ordinary move once', async () => {
    resetSpaceLoads();
    await loadCode('library');
    await mountAs('/s/library/search?q=strict', 'u1', true);
    await wait(PLACE_PAUSE_MS + 10);
    expect(put).toHaveBeenCalledTimes(1);
    expect(valueOf(0).search).toBe('?q=strict');
  });

  it('unmount, then a fresh mount and a new move: saved once', async () => {
    resetSpaceLoads();
    await loadCode('library');
    const unmount = await mountAs('/s/library/search?q=old', 'u1');
    await wait(300);
    unmount();
    await mountAs('/s/library/search?q=new', 'u1');
    await wait(PLACE_PAUSE_MS + 10);
    expect(put).toHaveBeenCalledTimes(1);
    expect(valueOf(0).search).toBe('?q=new');
  });
});

describe('rule 2: only a Space that loaded and that the user can open', () => {
  it('saves nothing for a Space whose code did not load', async () => {
    await start('/s/library/search?q=a', ALL_SCOPES, []);
    await wait(PLACE_PAUSE_MS * 2);
    await go('/spaces');
    await wait(PLACE_LOAD_WAIT_MS + 1);
    expect(put).not.toHaveBeenCalled();
  });

  it('saves nothing for a Space the user cannot open', async () => {
    await start('/s/library/search?q=a', ['spaces.agents:open']);
    await wait(PLACE_PAUSE_MS * 2);
    await go('/spaces');
    expect(put).not.toHaveBeenCalled();
  });

  it('saves nothing for a Space the registry does not know', async () => {
    await start('/s/nope/x', ALL_SCOPES, ['nope']);
    await wait(PLACE_PAUSE_MS * 2);
    expect(put).not.toHaveBeenCalled();
  });
});

describe('rule 3: what is left out of a saved address', () => {
  it.each(PLACE_DROPPED_KEYS)('does not save the query key %s', async (key) => {
    await start(`/s/library/search?q=a&${key}=secret&page=2`);
    await wait(PLACE_PAUSE_MS);
    expect(valueOf(0).search).toBe('?q=a&page=2');
    expect(JSON.stringify(put.mock.calls[0])).not.toContain('secret');
  });
});

describe('rule 3: the three token keys, written out', () => {
  it.each(['access_token', 'id_token', 'refresh_token'])(
    'does not save %s, alone or in the middle of a query',
    async (key) => {
      await start(`/s/library/search?q=a&${key}=secret&page=2`);
      await wait(PLACE_PAUSE_MS);
      expect(valueOf(0).search).toBe('?q=a&page=2');
      await go(`/s/library/search?${key}=secret`);
      await wait(PLACE_PAUSE_MS);
      expect(valueOf(1).search).toBe('');
      expect(JSON.stringify(put.mock.calls)).not.toContain('secret');
    }
  );
});

describe('rule 4: size', () => {
  it('drops a query past 16 KB and keeps the path', async () => {
    await start(`/s/library/search?q=${'z'.repeat(PLACE_ITEM_MAX_BYTES + 5)}`);
    await wait(PLACE_PAUSE_MS);
    expect(put).toHaveBeenCalledTimes(1);
    expect(valueOf(0).path).toBe('/s/library/search');
    expect(valueOf(0).search).toBe('');
    expect(JSON.stringify(valueOf(0)).length).toBeLessThanOrEqual(PLACE_ITEM_MAX_BYTES);
  });

  it('cuts the title at 200 characters', async () => {
    await start(`/s/library/search?q=${'w'.repeat(900)}`);
    await wait(PLACE_PAUSE_MS);
    expect(valueOf(0).title.length).toBe(PLACE_TITLE_MAX);
  });
});

describe('rule 5: in flight, tenant switch and sign-out', () => {
  it('registers the write as work in flight while it runs', async () => {
    let finish!: () => void;
    put.mockReturnValue(new Promise<void>((resolve) => (finish = resolve)));
    await start('/s/library/search?q=a');
    await wait(PLACE_PAUSE_MS);
    expect(hasInFlightWork()).toBe(true);
    await act(async () => {
      finish();
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(hasInFlightWork()).toBe(false);
  });

  it('writes one after the other, so an older write never lands after a newer one', async () => {
    let finish!: () => void;
    put.mockReturnValueOnce(new Promise<void>((resolve) => (finish = resolve)));
    await start('/s/library/search?q=first');
    await wait(PLACE_PAUSE_MS);
    await go('/s/library/search?q=second');
    await wait(PLACE_PAUSE_MS);
    expect(put).toHaveBeenCalledTimes(1);
    await act(async () => {
      finish();
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(put).toHaveBeenCalledTimes(2);
    expect(valueOf(1).search).toBe('?q=second');
  });

  it('drops a write when a tenant switch is running at send time', async () => {
    await start('/s/library/search?q=a');
    const end = beginTenantChange('t1');
    await wait(PLACE_PAUSE_MS);
    end();
    expect(put).not.toHaveBeenCalled();
    expect(log.warn).toHaveBeenCalled();
  });

  it('drops a write made before a switch that changed the tenant', async () => {
    await start('/s/library/search?q=a');
    await wait(300);
    const end = beginTenantChange('t1');
    noteSessionTenant('t2');
    end();
    await wait(PLACE_PAUSE_MS);
    expect(put).not.toHaveBeenCalled();
  });

  it('drops the write on the fast leave that a tenant switch started', async () => {
    await start('/s/library/search?q=a');
    const end = beginTenantChange('t1');
    await go('/spaces');
    end();
    expect(put).not.toHaveBeenCalled();
  });

  it('drops a write after sign-out', async () => {
    await start('/s/library/search?q=a');
    await wait(300);
    await act(async () => setUser(null));
    await wait(PLACE_PAUSE_MS);
    expect(put).not.toHaveBeenCalled();
  });

  it('drops a write when another user signs in before it is sent', async () => {
    await start('/s/library/search?q=a');
    await wait(300);
    await act(async () => setUser(userOf(ALL_SCOPES, 't1', 'u2')));
    await wait(PLACE_PAUSE_MS);
    expect(put).not.toHaveBeenCalledWith(KEY('library'), expect.anything());
  });

  it('a failed write is logged, not thrown, and the next one still goes', async () => {
    put.mockRejectedValueOnce(new Error('offline'));
    await start('/s/library/search?q=a');
    await wait(PLACE_PAUSE_MS);
    expect(log.warn).toHaveBeenCalled();
    await go('/s/library/search?q=b');
    await wait(PLACE_PAUSE_MS);
    expect(put).toHaveBeenCalledTimes(2);
    expect(hasInFlightWork()).toBe(false);
  });
});

describe('rule 5: a slow answer does not hold the later writes', () => {
  it('a manifest that never answers does not stop the next write; the Space id names the row', async () => {
    manifestGate.held = new Promise(() => {});
    await start('/s/library/search?q=a');
    await wait(PLACE_PAUSE_MS + PLACE_MANIFEST_TIMEOUT_MS);
    expect(put).toHaveBeenCalledTimes(1);
    expect(valueOf(0).title).toBe('library · SPACES.PAGE_SEARCH · “a”');
    expect(hasInFlightWork()).toBe(false);
    manifestGate.held = null;
    await go('/s/agents/chat1');
    await wait(PLACE_PAUSE_MS);
    expect(put.mock.calls.map((c) => c[0])).toEqual([KEY('library'), KEY('agents')]);
  });

  it('a server that never answers does not hold the next write for ever', async () => {
    put.mockReturnValueOnce(new Promise(() => {}));
    await start('/s/library/search?q=a');
    await wait(PLACE_PAUSE_MS);
    expect(hasInFlightWork()).toBe(true);
    await go('/s/library/search?q=b');
    await wait(PLACE_PAUSE_MS + PLACE_WRITE_TIMEOUT_MS);
    expect(put).toHaveBeenCalledTimes(2);
    expect(valueOf(1).search).toBe('?q=b');
    expect(hasInFlightWork()).toBe(false);
  });

  it('drops the write when a tenant switch starts while the manifest is awaited', async () => {
    let release!: () => void;
    manifestGate.held = new Promise<void>((resolve) => (release = resolve));
    await start('/s/library/search?q=a');
    await wait(PLACE_PAUSE_MS);
    const end = beginTenantChange('t1');
    await act(async () => {
      release();
      await vi.advanceTimersByTimeAsync(0);
    });
    end();
    expect(put).not.toHaveBeenCalled();
  });
});

describe('rule 6 and 14: the title', () => {
  it('uses the title a Space set instead of the one it builds', async () => {
    await start('/s/library/search?q=a');
    await act(async () => setSpaceTitle('library', 'Harbor results'));
    await wait(PLACE_PAUSE_MS);
    expect(put).toHaveBeenCalledTimes(1);
    expect(valueOf(0).title).toBe('Harbor results');
  });

  it('keeps that title when the user leaves inside the pause, though the Space clears it on unmount', async () => {
    await start('/s/library/search?q=a');
    await act(async () => setSpaceTitle('library', 'Harbor results'));
    await wait(300);
    // The Space unmounts as the user leaves: its hook clears the title after the move shows.
    await act(async () => {
      router.history.push('/spaces');
      await vi.advanceTimersByTimeAsync(0);
      setSpaceTitle('library', undefined);
    });
    expect(put).toHaveBeenCalledTimes(1);
    expect(valueOf(0).title).toBe('Harbor results');
  });

  it('goes back to the built title when the Space clears its own while it stays open', async () => {
    await start('/s/library/search?q=a');
    await act(async () => setSpaceTitle('library', 'Harbor results'));
    await act(async () => setSpaceTitle('library', undefined));
    await wait(PLACE_PAUSE_MS);
    expect(valueOf(0).title).toBe('Library · SPACES.PAGE_SEARCH · “a”');
  });

  it('cuts a title a Space set at 200 characters and puts it on one line', async () => {
    await start('/s/library/search');
    await act(async () => setSpaceTitle('library', `a\n${'t'.repeat(400)}`));
    await wait(PLACE_PAUSE_MS);
    expect(valueOf(0).title.length).toBe(PLACE_TITLE_MAX);
    expect(valueOf(0).title).not.toContain('\n');
  });

  it('a title set later saves a new place after the pause', async () => {
    await start('/s/library/search?q=a');
    await wait(PLACE_PAUSE_MS);
    await act(async () => setSpaceTitle('library', 'Better title'));
    await wait(PLACE_PAUSE_MS);
    expect(put).toHaveBeenCalledTimes(2);
    expect(valueOf(1).title).toBe('Better title');
  });

  it('writes nothing to the server by itself when a title is set and no Space is open', async () => {
    await start('/spaces');
    await act(async () => setSpaceTitle('library', 'x'));
    await wait(PLACE_PAUSE_MS * 2);
    expect(put).not.toHaveBeenCalled();
  });
});
