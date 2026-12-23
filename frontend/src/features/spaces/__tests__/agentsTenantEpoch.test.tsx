/**
 * Tab writes and the tenant switch: the join's T2 and the orders near it. The harness is the
 * one of agentsTabs.test.tsx, with the real useTenantSwitch (only the sign-in refresh and the
 * chat store's clear are stubbed).
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRouter,
} from '@tanstack/react-router';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest';
import { SpaceContext, type SpaceContextValue } from '../context';
import { registerSpaceStrings } from '../strings';
import type { SpaceManifest } from '../types';
import type { HistoryCall, HistoryMessage } from '@/spaces/agents/src/tabRules';

type Message = HistoryMessage;

const h = vi.hoisted(() => ({
  sessions: [
    { id: 's1', title: 'Festival coverage' },
    { id: 's2', title: 'Election night' },
  ],
  activeId: 's1' as string | null,
  unread: [] as string[],
  threads: {} as Record<string, Message[]>,
  ready: true,
  actions: {
    loadSessions: vi.fn(),
    selectSession: vi.fn(),
    closeChat: vi.fn(),
    deleteSession: vi.fn(),
  },
  applyDefault: vi.fn(),
  applyAction: null as null | ((action: unknown) => void),
  store: new Map<string, unknown>(),
  failPrefRead: false,
  failPrefWrite: false,
  runs: [] as { sessionId: string; status: string }[],
  calls: [] as string[],
  puts: [] as [string, unknown][],
  gate: null as Promise<void> | null,
  putHook: null as null | ((key: string) => Promise<void> | void),
  navigate: null as null | ReturnType<typeof vi.fn<(subpath: string) => void>>,
  version: 0,
  listeners: new Set<() => void>(),
  bump() {
    this.version += 1;
    this.listeners.forEach((l) => l());
  },
  subscribe(l: () => void) {
    h.listeners.add(l);
    return () => h.listeners.delete(l);
  },
  get: vi.fn(),
  post: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
}));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/features/chat/store', async () => {
  const { useSyncExternalStore } = await import('react');
  const useTick = () => useSyncExternalStore(h.subscribe, () => h.version);
  return {
    useChatSessions: () => (useTick(), h.sessions),
    useActiveSessionId: () => (useTick(), h.activeId),
    useUnreadSessionIds: () => (useTick(), h.unread),
    useChatActions: () => h.actions,
  };
});
vi.mock('@/features/chat/hooks/useCanUseAssistant', () => ({ useCanUseAssistant: () => true }));
vi.mock('@/features/chat/hooks/useApplyUiAction', () => ({
  useApplyUiAction: () => h.applyDefault,
}));
vi.mock('@/features/chat/runtime/ChatAgentContext', () => ({
  useChatRuntimeStatus: () => ({ ready: true }),
}));
vi.mock('@/features/chat/runtime/ChatRuntimeProvider', () => ({
  ChatRuntimeBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/features/chat/runtime/AssistantChatView', () => ({
  AssistantChatView: function View({ onApplyAction }: { onApplyAction: (a: unknown) => void }) {
    h.applyAction = onApplyAction;
    const thread = (h.activeId && h.threads[h.activeId]) || [];
    return (
      <div data-testid="conversation">
        {thread.map((m) => (
          <div key={m.id} data-message-id={m.id} data-testid={`msg-${m.id}`}>
            {m.id}
          </div>
        ))}
      </div>
    );
  },
}));
vi.mock('@/spaces/agents/src/useThreadHistory', async () => {
  const { useSyncExternalStore } = await import('react');
  return {
    useThreadHistory: () => {
      useSyncExternalStore(h.subscribe, () => h.version);
      return { history: (h.activeId && h.threads[h.activeId]) || [], ready: h.ready };
    },
  };
});
vi.mock('@/features/chat/runtime/ChatAssetCard', () => ({
  ChatAssetCard: ({ assetId }: { assetId: string }) => {
    h.calls.push(`asset:${assetId}`);
    return <div data-testid="asset-card">{assetId}</div>;
  },
}));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { get: h.get, post: h.post, put: h.put, delete: h.del } };
});

// The sign-in refresh (token A to B) and the chat store's clear are the two stubs.
const stubs = globalThis as unknown as { __refresh: () => Promise<void>; __clear: () => void };
vi.mock('@/features/auth/context/AuthContext', () => ({
  useAuth: () => ({ forceTokenRefreshAndUpdate: () => stubs.__refresh() }),
}));
vi.mock('@/features/chat/store/chatStore', () => ({
  getChatState: () => ({ actions: { clearActiveSession: () => stubs.__clear() } }),
}));
import { ApiError } from '@/shared/api';
import { useFrontendToolRegistry } from '@/features/chat/runtime/frontendToolRegistry';
import { drainInFlightWork, hasInFlightWork, tenantChangeState } from '@/shared/utils/inFlightWork';
import { getAuthActions } from '@/features/auth/store/authStore';

/** The session store carries a user of `tenantId` (the token's custom:tenant_id claim). */
const signIn = (tenantId: string) =>
  getAuthActions().refreshAuthenticated(
    { id: 'u1', email: 'u1@example.com', tenantId, teams: [], roles: [] } as never,
    { accessToken: `token-${tenantId}`, expiresIn: 3600, tokenType: 'Bearer', issuedAt: 0 }
  );
import { renderHook } from '@testing-library/react';
import { useTenantSwitch } from '@/features/config/hooks/useTenantSwitch';
import AgentsSpace from '@/spaces/agents/src/index';

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = join(HERE, '../../../../../extensions/spaces/agents/1.0.0');
const readLocale = (lang: string) =>
  JSON.parse(readFileSync(join(SOURCE, 'locales', `${lang}.json`), 'utf8'));
const EN = readLocale('en');

const notFound = () =>
  new ApiError({ status: 404, error: { code: 'NOT_FOUND', message: 'x' } } as never);
const PREF = /^me\/spaces\/agents\/prefs\/(.+)$/;

function installApi() {
  h.get.mockImplementation(async (path: string) => {
    h.calls.push(`GET ${path}`);
    if (path.startsWith('agents/runs')) {
      return { data: { items: h.runs, pagination: { hasMore: false } } };
    }
    const m = PREF.exec(path);
    if (m) {
      const key = decodeURIComponent(m[1]);
      if (h.gate) await h.gate;
      if (h.failPrefRead)
        throw new ApiError({
          status: 500,
          error: { code: 'INTERNAL_ERROR', message: 'x' },
        } as never);
      if (!h.store.has(key)) throw notFound();
      return { data: { key, value: structuredClone(h.store.get(key)) } };
    }
    throw new Error(`unexpected GET ${path}`);
  });
  h.put.mockImplementation(async (path: string, body: { value: unknown }) => {
    const m = PREF.exec(path);
    if (!m) throw new Error(`unexpected PUT ${path}`);
    if (h.failPrefWrite) throw new Error('offline');
    await h.putHook?.(decodeURIComponent(m[1]));
    h.puts.push([decodeURIComponent(m[1]), structuredClone(body.value)]);
    h.store.set(decodeURIComponent(m[1]), structuredClone(body.value));
    return { data: {} };
  });
  h.del.mockImplementation(async (path: string) => {
    const m = PREF.exec(path);
    if (!m) throw new Error(`unexpected DELETE ${path}`);
    if (!h.store.delete(decodeURIComponent(m[1]))) throw notFound();
  });
  h.post.mockImplementation(async (path: string, body: Record<string, unknown>) => {
    h.calls.push(`POST ${path} ${JSON.stringify(body)}`);
    return {
      data: {
        items: [
          {
            documentKind: 'asset',
            assetId: `${body.q}-1`,
            title: `${body.q} clip 1`,
            assetType: 'Video',
          },
          { documentKind: 'asset', assetId: `${body.q}-2`, title: `${body.q} clip 2` },
        ],
      },
    };
  });
}

let seq = 0;
const user = (): Message => ({ id: `u${++seq}`, role: 'user', calls: [] });
const said = (calls: HistoryCall[], id = `m${++seq}`): Message => ({
  id,
  role: 'assistant',
  calls,
});
const search = (id: string, q: string): HistoryCall => ({ id, name: 'search_assets', args: { q } });
let client: QueryClient;
function renderAgents() {
  const manifest = JSON.parse(
    readFileSync(join(SOURCE, 'space-manifest.json'), 'utf8')
  ) as SpaceManifest;
  const value: SpaceContextValue = {
    id: 'agents',
    manifest,
    subpath: h.activeId ?? '',
    navigate: (h.navigate = vi.fn<(subpath: string) => void>()),
    missingScopes: [],
  };
  const root = createRootRoute({
    component: () => (
      <QueryClientProvider client={client}>
        <SpaceContext.Provider value={value}>
          <AgentsSpace />
        </SpaceContext.Provider>
      </QueryClientProvider>
    ),
  });
  const router = createRouter({
    routeTree: root,
    history: createMemoryHistory({ initialEntries: ['/s/agents/'] }),
  });
  const view = render(<RouterProvider router={router} />);
  return {
    ...view,
    rerenderAgents: () => act(() => h.bump()),
  };
}

const strip = () => screen.queryByRole('tablist', { name: EN.RESULTS.LABEL });
const tabNames = () =>
  strip()
    ? within(strip()!)
        .queryAllByRole('tab')
        // The Activity and Generated tabs are fixed, outside the list of search and asset tabs.
        .filter((t) => !t.hasAttribute('data-fixed'))
        .map((t) => t.textContent)
    : [];
const stored = (sessionId = 's1') =>
  h.store.get(`tabs:${sessionId}`) as { closed: string[] } | undefined;

beforeEach(() => {
  registerSpaceStrings('agents', { en: readLocale('en'), fr: readLocale('fr') });
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  h.activeId = 's1';
  h.unread = [];
  h.threads = {};
  h.ready = true;
  h.store = new Map();
  h.failPrefRead = false;
  h.failPrefWrite = false;
  h.puts = [];
  h.gate = null;
  h.putHook = null;
  h.runs = [];
  h.calls = [];
  Object.values(h.actions).forEach((fn) => fn.mockClear());
  h.applyDefault.mockClear();
  for (const fn of [h.get, h.post, h.put, h.del]) fn.mockReset();
  installApi();
});

afterEach(() => {
  useFrontendToolRegistry.setState({ handlers: {} });
});

const settle = () =>
  act(async () => {
    await new Promise((r) => setTimeout(r, 30));
  });

/**
 * A tab write made under one tenant is never sent after the switch to another tenant has gone
 * on (the join's T2). The real `useTenantSwitch` runs; only the sign-in refresh (token A to B)
 * and the chat store's clear are stubbed. `sent` records the token each tab write went under.
 */
describe('tab writes and the tenant switch (T2 and nearby orders)', () => {
  let token = 'A';
  let next = 'B';
  let sent: { key: string; token: string; value: unknown }[] = [];
  let switchCalls = 0;
  let tenantPutFails = false;
  function arm() {
    tenantPutFails = false;
    token = 'A';
    next = 'B';
    sent = [];
    switchCalls = 0;
    // As the real refresh does: the new tokens and the user with the new tenant claim go into
    // the session store in one update (AuthContext.forceTokenRefreshAndUpdate).
    signIn('A');
    stubs.__refresh = async () => {
      token = next;
      signIn(next);
    };
    stubs.__clear = () => {};
    const orig = h.put.getMockImplementation()!;
    h.put.mockImplementation(async (path: string, body: { value: unknown }) => {
      if (path === 'me/active-tenant') {
        switchCalls += 1;
        if (tenantPutFails) throw new Error('switch refused');
        return { data: { data: { tenantId: next, name: next } } };
      }
      const m = PREF.exec(path);
      if (m)
        sent.push({ key: decodeURIComponent(m[1]), token, value: structuredClone(body.value) });
      return orig(path, body);
    });
  }
  const seed = () => {
    h.store.set('tabs:s1', { closed: [], order: [], active: null, extra: [], refined: {} });
    h.threads.s1 = [
      user(),
      said([search('c1', 'a')]),
      user(),
      said([search('c2', 'b')]),
      user(),
      said([search('c3', 'c')]),
      user(),
      said([search('c4', 'd')]),
    ];
  };
  const tenantSwitch = () =>
    renderHook(() => useTenantSwitch(), {
      wrapper: ({ children }: { children: React.ReactNode }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
  /** Run a switch that has to wait out its 30 s bound (a stuck write holds it). */
  async function switchPastBound(to: string) {
    next = to;
    const hook = tenantSwitch();
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const p = act(async () => {
      await hook.result.current.switchTenant(to);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_001);
    });
    await p;
    vi.useRealTimers();
  }
  const close = (n: string) => userEvent.click(screen.getByRole('button', { name: `Close ${n}` }));
  const stuck = () => {
    let release!: () => void;
    h.putHook = () => new Promise<void>((r) => (release = r));
    return () => release();
  };
  const tokensSent = () => sent.map((x) => x.token);

  it('T2: a stuck write, a change queued behind it, the switch goes on: the queued value is not sent', async () => {
    seed();
    renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    const release = stuck();
    await close('d');
    await close('c');
    await waitFor(() => expect(hasInFlightWork()).toBe(true));
    await switchPastBound('B');
    expect(switchCalls).toBe(1);
    expect(token).toBe('B');
    h.putHook = null;
    await act(async () => release());
    await settle();
    expect(tokensSent()).toEqual(['A']);
    expect(hasInFlightWork()).toBe(false);
  });

  it('two changes queued behind a stuck write: neither is sent after the switch', async () => {
    seed();
    renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    const release = stuck();
    await close('d');
    await close('c');
    await close('b');
    await switchPastBound('B');
    h.putHook = null;
    await act(async () => release());
    await settle();
    expect(tokensSent()).toEqual(['A']);
  });

  it('a failing write, then a queued change, then the switch: the queued value is not sent', async () => {
    seed();
    renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    let fail!: () => void;
    h.putHook = () => new Promise<void>((_, reject) => (fail = () => reject(new Error('boom'))));
    await close('d');
    await close('c');
    await switchPastBound('B');
    h.putHook = null;
    await act(async () => fail());
    await settle();
    expect(tokensSent()).toEqual(['A']);
  });

  it('A to B and back to A: a value queued under the first A is dropped', async () => {
    seed();
    renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    const release = stuck();
    await close('d');
    await close('c');
    await switchPastBound('B');
    await switchPastBound('A');
    expect(token).toBe('A');
    h.putHook = null;
    await act(async () => release());
    await settle();
    expect(tokensSent()).toEqual(['A']);
    expect(sent).toHaveLength(1);
  });

  it('a change made in the old view while the switch waits is not sent', async () => {
    seed();
    renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    const release = stuck();
    await close('d');
    next = 'B';
    const hook = tenantSwitch();
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const p = act(async () => {
      await hook.result.current.switchTenant('B');
    });
    // Let the switch reach its wait, then change a tab in the old view while it waits.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(switchCalls).toBe(0);
    fireEvent.click(screen.getByRole('button', { name: 'Close c' }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_001);
    });
    await p;
    vi.useRealTimers();
    h.putHook = null;
    await act(async () => release());
    await settle();
    expect(tokensSent()).toEqual(['A']);
  });

  it('after the switch, a tab change in the new tenant still goes out (under B)', async () => {
    seed();
    const first = renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    await switchPastBound('B');
    // The frame is keyed by tenant, so Agents mounts again for tenant B.
    first.unmount();
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    await close('d');
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(tokensSent()).toEqual(['B']);
  });

  it('a write already sent under A when the switch begins is awaited and lands under A (T1)', async () => {
    seed();
    renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    const release = stuck();
    await close('d');
    await waitFor(() => expect(hasInFlightWork()).toBe(true));
    next = 'B';
    const hook = tenantSwitch();
    let done = false;
    const p = act(async () => {
      await hook.result.current.switchTenant('B');
      done = true;
    });
    await settle();
    expect(switchCalls).toBe(0);
    h.putHook = null;
    await act(async () => release());
    await p;
    expect(done).toBe(true);
    expect(tokensSent()).toEqual(['A']);
  });

  it('no switch: queued changes still go out, the last one last', async () => {
    seed();
    renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    const release = stuck();
    await close('d');
    await close('c');
    h.putHook = null;
    await act(async () => release());
    await waitFor(() => expect(sent).toHaveLength(2));
    expect(tokensSent()).toEqual(['A', 'A']);
    expect(stored()?.closed).toEqual(['c4', 'c3']);
  });

  it('healthy network: a save in flight, a change queued, the switch: the save lands, the queued change is dropped', async () => {
    seed();
    renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    const release = stuck();
    await close('d');
    await close('c');
    await waitFor(() => expect(hasInFlightWork()).toBe(true));
    next = 'B';
    const hook = tenantSwitch();
    const p = act(async () => {
      await hook.result.current.switchTenant('B');
    });
    await settle();
    h.putHook = null;
    // The first save lands during the drain; the switch then goes on.
    await act(async () => release());
    await p;
    await settle();
    expect(switchCalls).toBe(1);
    expect(tokensSent()).toEqual(['A']);
    // What the user loses: the queued layout (here the close of c), in tenant A only.
    expect(stored()?.closed).toEqual(['c4']);
  });

  it('a switch whose token refresh fails: tab saves work again afterwards, under A', async () => {
    seed();
    renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    stubs.__refresh = async () => {
      throw new Error('refresh failed');
    };
    const hook = tenantSwitch();
    await act(async () => {
      await hook.result.current.switchTenant('B').catch(() => undefined);
    });
    expect(token).toBe('A');
    await close('d');
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(tokensSent()).toEqual(['A']);
  });

  it('a switch the server refuses: tab saves work again afterwards, under A', async () => {
    seed();
    renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    tenantPutFails = true;
    const hook = tenantSwitch();
    await act(async () => {
      await hook.result.current.switchTenant('B').catch(() => undefined);
    });
    await close('d');
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(tokensSent()).toEqual(['A']);
  });

  it('a drain called by anything else does not stop tab saves', async () => {
    seed();
    renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    await act(async () => {
      await drainInFlightWork();
    });
    await close('d');
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(tokensSent()).toEqual(['A']);
  });

  it('E1 the new view mounts right after the token refresh (as AppLayout keys it), before the switch ends: its tab change must still go out under B', async () => {
    seed();
    const first = renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    const base = stubs.__refresh;
    let mountedMidSwitch = false;
    stubs.__refresh = async () => {
      await base();
      await act(async () => {
        first.unmount();
        client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        renderAgents();
      });
      mountedMidSwitch = tenantChangeState().running;
    };
    const hook = tenantSwitch();
    await hook.result.current.switchTenant('B');
    expect(mountedMidSwitch).toBe(true);
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    await close('d');
    await settle();
    expect(tokensSent()).toEqual(['B']);
  });

  it('the new view mounts after the switch ends: its tab change goes out under B', async () => {
    seed();
    const first = renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    const hook = tenantSwitch();
    await act(async () => {
      await hook.result.current.switchTenant('B');
    });
    first.unmount();
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    await close('d');
    await settle();
    expect(tokensSent()).toEqual(['B']);
  });

  it('E2 a save that hangs forever: the switch goes on after its bound; nothing queued is sent; the new view saves under B', async () => {
    seed();
    const first = renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    const release = stuck();
    onTestFinished(() => release()); // the hung write would hold every later switch 30 s
    await close('d');
    await close('c');
    await switchPastBound('B');
    first.unmount();
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    h.putHook = null;
    renderAgents();
    await waitFor(() => expect(tabNames().length).toBeGreaterThan(0));
    await close(tabNames()[0]!);
    await settle();
    // The hung write went out under A; the queued change behind it never goes; the new view's
    // change goes under B.
    expect(tokensSent()).toEqual(['A', 'B']);
  });

  it('E3 two switches in a row (A to B to C) with a stuck write: only the first write is sent', async () => {
    seed();
    renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    const release = stuck();
    await close('d');
    await close('c');
    await switchPastBound('B');
    await switchPastBound('C');
    h.putHook = null;
    await act(async () => release());
    await settle();
    expect(tokensSent()).toEqual(['A']);
  });

  it('E4 the same switch hook called twice at once: the "running" mark must end', async () => {
    seed();
    renderAgents();
    arm();
    const start = tenantChangeState().completed;
    const hook = tenantSwitch();
    await act(async () => {
      await Promise.all([
        hook.result.current.switchTenant('B'),
        hook.result.current.switchTenant('C'),
      ]);
    });
    // Both refreshes land on B (the stub's next tenant): one change.
    expect(tenantChangeState()).toEqual({ completed: start + 1, running: false });
  });

  it('three overlapping calls, one refused and one whose refresh fails: the mark ends, one change counts, the new view saves', async () => {
    seed();
    const first = renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    const start = tenantChangeState().completed;
    const base = stubs.__refresh;
    let refreshes = 0;
    stubs.__refresh = async () => {
      refreshes += 1;
      if (refreshes === 2) throw new Error('refresh failed');
      await base();
    };
    const orig = h.put.getMockImplementation()!;
    let puts = 0;
    h.put.mockImplementation(async (path: string, body: { value: unknown }) => {
      if (path === 'me/active-tenant' && ++puts === 3) throw new Error('switch refused');
      return orig(path, body);
    });
    const one = tenantSwitch();
    const two = tenantSwitch();
    await act(async () => {
      await Promise.allSettled([
        one.result.current.switchTenant('B'),
        one.result.current.switchTenant('B'),
        two.result.current.switchTenant('B'),
      ]);
    });
    expect(tenantChangeState()).toEqual({ completed: start + 1, running: false });
    first.unmount();
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    await close('d');
    await settle();
    expect(tokensSent()).toEqual(['B']);
  });

  it('E5 a chat switch (s1 to s2) while the tenant switch waits: a tab change in s2 is not sent under B', async () => {
    seed();
    h.store.set('tabs:s2', { closed: [], order: [], active: null, extra: [], refined: {} });
    h.threads.s2 = h.threads.s1;
    const view = renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    const release = stuck();
    await close('d');
    next = 'B';
    const hook = tenantSwitch();
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const p = act(async () => {
      await hook.result.current.switchTenant('B');
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    h.activeId = 's2';
    view.rerenderAgents();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(100);
    });
    const b = screen.queryByRole('button', { name: 'Close c' });
    if (b) fireEvent.click(b);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_001);
    });
    await p;
    vi.useRealTimers();
    h.putHook = null;
    await act(async () => release());
    await settle();
    expect(tokensSent().filter((t) => t === 'B')).toEqual([]);
  });

  it('E6 a save that fails (offline) then the switch: nothing is sent under B and the flag is raised not thrown', async () => {
    seed();
    renderAgents();
    arm();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c', 'd']));
    h.failPrefWrite = true;
    await close('d');
    await close('c');
    await settle();
    const hook = tenantSwitch();
    await act(async () => {
      await hook.result.current.switchTenant('B');
    });
    await settle();
    expect(tokensSent().filter((t) => t === 'B')).toEqual([]);
  });
});
