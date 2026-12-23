/**
 * The Agents results tabs in the page: the prototype's cases end to end through the real
 * tab rules, the real preference hooks and the real frontend tool registry, with the API,
 * the chat store and the thread mocked.
 */
import { act, render, screen, waitFor, within } from '@testing-library/react';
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
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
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
    clearActiveSession: vi.fn(),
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
// The result cards are Console's own `AssetCard`. jsdom has no layout, so the virtual grid would
// draw no rows: it is replaced by a plain list that presses like the real grid does. The
// card, its thumbnail and its fields stay real. The action hook needs the whole app's stores.
vi.mock('@/shared/components/cards', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/cards')>();
  return {
    ...actual,
    VirtualCardGrid: ({
      items,
      renderCard,
      onOpen,
      'aria-label': label,
    }: {
      items: { id: string }[];
      renderCard: (item: { id: string }, onPress: () => void) => React.ReactNode;
      onOpen?: (item: { id: string }) => void;
      'aria-label': string;
    }) => (
      <div role="list" aria-label={label}>
        {items.map((item) => (
          <div role="listitem" key={item.id}>
            {renderCard(item, () => onOpen?.(item))}
          </div>
        ))}
      </div>
    ),
    useAssetCardActions: () => ({
      getActions: () => [
        {
          id: 'open',
          labelKey: 'CARD_ACTIONS.OPEN',
          icon: () => null,
          placement: 'primary',
          onAction: () => {},
        },
      ],
      dialogs: null,
    }),
  };
});
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { get: h.get, post: h.post, put: h.put, delete: h.del } };
});

import { ApiError } from '@/shared/api';
import { useFrontendToolRegistry } from '@/features/chat/runtime/frontendToolRegistry';
import { drainInFlightWork, hasInFlightWork } from '@/shared/utils/inFlightWork';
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
            assetId: `${String(body.q).replace(/\s+/g, '_')}-1`,
            title: `${body.q} clip 1`,
            assetType: 'Video',
          },
          {
            documentKind: 'asset',
            assetId: `${String(body.q).replace(/\s+/g, '_')}-2`,
            title: `${body.q} clip 2`,
          },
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
const asset = (id: string, assetId: string): HistoryCall => ({
  id,
  name: 'medialake-api___get_asset',
  args: { asset_id: assetId },
});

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
// The strip also holds the two fixed tabs (Activity, Generated), outside the 12-tab list: these
// helpers read the search and asset tabs only.
const realTabs = () => (strip() ? within(strip()!).queryAllByRole('tab') : []);
const tabNames = () =>
  realTabs()
    .filter((t) => !t.hasAttribute('data-fixed'))
    .map((t) => t.textContent);
const activeTab = () =>
  realTabs()
    .filter((t) => !t.hasAttribute('data-fixed'))
    .find((t) => t.getAttribute('aria-selected') === 'true')?.textContent;
const stored = (sessionId = 's1') =>
  h.store.get(`tabs:${sessionId}`) as
    | {
        closed: string[];
        order: string[];
        active: string | null;
        extra: unknown[];
        refined: Record<string, string>;
      }
    | undefined;
const searches = () => h.calls.filter((c) => c.startsWith('POST search'));
const assetLoads = () => h.calls.filter((c) => c.startsWith('asset:'));

/** Append to the active thread as the live conversation would, and re-render. */
async function append(
  view: { rerenderAgents: () => Promise<void> | void },
  ...messages: Message[]
) {
  const id = h.activeId!;
  h.threads[id] = [...(h.threads[id] ?? []), ...messages];
  await view.rerenderAgents();
}

/** Run the page tool as the runtime would, and store its answer on the call part. */
async function callRefine(callId: string, args: Record<string, unknown>) {
  const handler = useFrontendToolRegistry.getState().handlers.results_refine;
  expect(handler).toBeDefined();
  let answer: unknown;
  await act(async () => {
    answer = await handler!(args, { toolCallId: callId });
  });
  return answer as {
    refined: boolean;
    tab_id?: string;
    reason?: string;
    tabs: { tab_id: string }[];
  };
}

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

/**
 * The page is mounted and its stored item is read. It used to be the empty note ("Results the
 * assistant finds show here"); a session with no tabs now has no results panel at all, so the
 * barrier is the conversation on screen and the pending reads flushed.
 */
const settled = async () => {
  await screen.findByTestId('conversation');
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
};

/** Delete a session from its row's "..." menu. */
const chooseDelete = async (title: string) => {
  await userEvent.click(await screen.findByRole('button', { name: `Actions for ${title}` }));
  await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.DELETE_ACTION }));
};

describe('the results column', () => {
  it('has no results panel before any result (it stays closed until a tab exists)', async () => {
    renderAgents();
    await settled();
    expect(screen.queryByRole('complementary')).toBeNull();

    expect(strip()).toBeNull();
  });

  it('a session with no history has no tabs and loads nothing but its stored item', async () => {
    renderAgents();
    await settled();
    expect(searches()).toEqual([]);
    expect(assetLoads()).toEqual([]);
  });
});

describe('new tab, focus, refine in place', () => {
  it('a new search opens a new tab and runs its stored request', async () => {
    const view = renderAgents();
    await append(view, user(), said([search('c1', 'festival')]));
    await waitFor(() => expect(tabNames()).toEqual(['festival']));
    expect(activeTab()).toBe('festival');
    await screen.findByText('festival clip 1');
    expect(searches()).toEqual(['POST search {"q":"festival"}']);
  });

  it('a second, different search opens a second tab and focuses it', async () => {
    const view = renderAgents();
    await append(view, user(), said([search('c1', 'festival')]));
    await append(view, user(), said([search('c2', 'mayor')]));
    await waitFor(() => expect(tabNames()).toEqual(['festival', 'mayor']));
    expect(activeTab()).toBe('mayor');
  });

  it('opening an asset again focuses its tab instead of opening a second one', async () => {
    const view = renderAgents();
    await append(view, user(), said([asset('c1', 'A1')]));
    await append(view, user(), said([search('c2', 'mayor')]));
    await waitFor(() => expect(activeTab()).toBe('mayor'));
    await append(view, user(), said([asset('c3', 'A1')]));
    await waitFor(() => expect(activeTab()).toBe('A1'));
    expect(tabNames()).toEqual(['A1', 'mayor']);
  });

  it('a results_refine call naming an open tab updates it in place; the id is kept', async () => {
    const view = renderAgents();
    await append(view, user(), said([search('c1', 'festival')]));
    await waitFor(() => expect(tabNames()).toEqual(['festival']));
    const answer = await callRefine('r1', { tab_id: 'c1' });
    expect(answer).toEqual({
      refined: true,
      tab_id: 'c1',
      tabs: [{ tab_id: 'c1', kind: 'search', title: 'festival' }],
    });
    // The runtime stores the answer on the call part, then the next call arrives.
    await append(view, user(), {
      id: 'm-r',
      role: 'assistant',
      calls: [
        { id: 'r1', name: 'results_refine', args: { tab_id: 'c1' }, result: answer },
        search('c2', 'festival drone'),
      ],
    });
    await waitFor(() => expect(tabNames()).toEqual(['festival drone']));
    await screen.findByText('festival drone clip 1');
    await waitFor(() => expect(stored()?.refined).toEqual({ r1: 'c1' }));
    expect(searches()).toEqual([
      'POST search {"q":"festival"}',
      'POST search {"q":"festival drone"}',
    ]);
  });

  it('a results_refine call with no tab_id or an unknown one changes nothing', async () => {
    const view = renderAgents();
    await append(view, user(), said([search('c1', 'festival')]));
    await waitFor(() => expect(tabNames()).toEqual(['festival']));
    expect(await callRefine('r1', {})).toMatchObject({ refined: false, reason: 'no_tab_id' });
    expect(await callRefine('r2', { tab_id: 'nope' })).toMatchObject({
      refined: false,
      reason: 'unknown_tab',
    });
    expect(tabNames()).toEqual(['festival']);
    await waitFor(() => expect(stored()).toBeUndefined());
  });

  it('a refine naming a closed tab is unknown and opens nothing', async () => {
    const view = renderAgents();
    await append(view, user(), said([search('c1', 'festival')]), user(), said([search('c2', 'b')]));
    await waitFor(() => expect(tabNames()).toEqual(['festival', 'b']));
    await userEvent.click(screen.getByRole('button', { name: 'Close festival' }));
    expect(await callRefine('r1', { tab_id: 'c1' })).toMatchObject({
      refined: false,
      reason: 'unknown_tab',
    });
  });

  it('a turn with no result changes no tab', async () => {
    const view = renderAgents();
    await append(view, user(), said([search('c1', 'festival')]));
    await waitFor(() => expect(tabNames()).toEqual(['festival']));
    await append(view, user(), said([]));
    expect(tabNames()).toEqual(['festival']);
  });
});

describe('only the active tab loads', () => {
  it('a background tab does not run its request until it is shown', async () => {
    const view = renderAgents();
    await append(view, user(), said([search('c1', 'a')]), user(), said([search('c2', 'b')]));
    await waitFor(() => expect(activeTab()).toBe('b'));
    await screen.findByText('b clip 1');
    expect(searches()).toEqual(['POST search {"q":"b"}']);
    await userEvent.click(screen.getByRole('tab', { name: 'a' }));
    await screen.findByText('a clip 1');
    expect(searches()).toEqual(['POST search {"q":"b"}', 'POST search {"q":"a"}']);
  });

  it('an asset tab loads only when active', async () => {
    const view = renderAgents();
    await append(view, user(), said([asset('c1', 'A1')]), user(), said([search('c2', 'b')]));
    await waitFor(() => expect(activeTab()).toBe('b'));
    expect(assetLoads()).toEqual([]);
    await userEvent.click(screen.getByRole('tab', { name: 'A1' }));
    expect(await screen.findByTestId('asset-card')).toHaveTextContent('A1');
    expect(screen.getByRole('link', { name: EN.RESULTS.OPEN_IN_LIBRARY })).toHaveAttribute(
      'href',
      '/assets/A1'
    );
  });
});

describe('close, reopen from the message, message and tab linking', () => {
  it('closing a tab stores it; clicking its message reopens and focuses it', async () => {
    const view = renderAgents();
    await append(
      view,
      user(),
      said([search('c1', 'festival')], 'mA'),
      user(),
      said([search('c2', 'b')], 'mB')
    );
    await waitFor(() => expect(tabNames()).toEqual(['festival', 'b']));
    await userEvent.click(screen.getByRole('button', { name: 'Close festival' }));
    await waitFor(() => expect(tabNames()).toEqual(['b']));
    await waitFor(() => expect(stored()?.closed).toEqual(['c1']));
    await userEvent.click(screen.getByTestId('msg-mA'));
    await waitFor(() => expect(tabNames()).toEqual(['festival', 'b']));
    expect(activeTab()).toBe('festival');
    await waitFor(() => expect(stored()?.closed).toEqual([]));
  });

  it('selecting a tab brings its message into view', async () => {
    const view = renderAgents();
    await append(
      view,
      user(),
      said([search('c1', 'a')], 'mA'),
      user(),
      said([search('c2', 'b')], 'mB')
    );
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b']));
    const node = screen.getByTestId('msg-mA');
    const scroll = vi.fn();
    node.scrollIntoView = scroll;
    await userEvent.click(screen.getByRole('tab', { name: 'a' }));
    expect(scroll).toHaveBeenCalled();
  });
});

describe('overflow past twelve', () => {
  it('the oldest go to the "more" menu; picking one brings it back into the strip', async () => {
    const view = renderAgents();
    const turns: Message[] = [];
    for (let i = 1; i <= 13; i++) turns.push(user(), said([search(`c${i}`, `t${i}`)]));
    await append(view, ...turns);
    await waitFor(() => expect(tabNames()).toHaveLength(12));
    expect(tabNames()[0]).toBe('t2');
    await userEvent.click(screen.getByRole('button', { name: '1 more tabs' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: 't1' }));
    await waitFor(() => expect(activeTab()).toBe('t1'));
    expect(tabNames()).toHaveLength(12);
    expect(tabNames()).not.toContain('t2');
    await waitFor(() => expect(stored()?.order).toEqual(['c1']));
  });
});

describe('tabs come back after a reload and a session switch', () => {
  it('rebuilds from history and the stored item after a reload', async () => {
    h.threads.s1 = [
      user(),
      said([search('c1', 'a')]),
      user(),
      said([search('c2', 'b')]),
      user(),
      said([search('c3', 'c')]),
    ];
    h.store.set('tabs:s1', { closed: ['c3'], order: [], active: 'c1', extra: [], refined: {} });
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b']));
    expect(activeTab()).toBe('a');
    await screen.findByText('a clip 1');
    expect(searches()).toEqual(['POST search {"q":"a"}']);
  });

  it('a tab the user picked is stored as the active one and shows after a remount', async () => {
    h.threads.s1 = [
      user(),
      said([search('c1', 'festival')]),
      user(),
      said([search('c2', 'mayor')]),
    ];
    const first = renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['festival', 'mayor']));
    await userEvent.click(screen.getByRole('tab', { name: 'festival' }));
    await waitFor(() => expect(stored()?.active).toBe('c1'));
    expect(activeTab()).toBe('festival');
    first.unmount();
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['festival', 'mayor']));
    expect(activeTab()).toBe('festival');
  });

  it('after a reload a refined tab is one tab, bound by the stored map (no answer in history)', async () => {
    h.threads.s1 = [
      user(),
      said([search('c1', 'festival')]),
      user(),
      said([
        {
          id: 'r1',
          name: 'results_refine',
          args: { tab_id: 'c1' },
          result: 'Restored from an earlier visit to this chat; not run again.',
        },
        search('c2', 'drone'),
      ]),
    ];
    h.store.set('tabs:s1', {
      closed: [],
      order: [],
      active: 'c1',
      extra: [],
      refined: { r1: 'c1' },
    });
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['drone']));
  });

  it('known gap: without the stored binding the refined tab shows as two tabs', async () => {
    h.threads.s1 = [
      user(),
      said([search('c1', 'festival')]),
      user(),
      said([{ id: 'r1', name: 'results_refine', args: { tab_id: 'c1' } }, search('c2', 'drone')]),
    ];
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['festival', 'drone']));
  });

  it('a tab opened from inside a tab is stored and comes back after a reload', async () => {
    h.threads.s1 = [user(), said([search('c1', 'festival')])];
    const first = renderAgents();
    await screen.findByText('festival clip 1');
    await userEvent.click(screen.getByRole('article', { name: 'festival clip 2' }));
    await waitFor(() => expect(tabNames()).toEqual(['festival', 'festival-2']));
    expect(activeTab()).toBe('festival-2');
    await waitFor(() => expect(stored()?.extra).toHaveLength(1));
    first.unmount();
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['festival', 'festival-2']));
    expect(activeTab()).toBe('festival-2');
  });

  it("switching session shows that session's tabs and back again", async () => {
    h.threads.s1 = [user(), said([search('c1', 'one')])];
    h.threads.s2 = [user(), said([search('d1', 'two')]), user(), said([search('d2', 'three')])];
    h.store.set('tabs:s2', { closed: [], order: [], active: 'd1', extra: [], refined: {} });
    const view = renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['one']));
    h.activeId = 's2';
    await view.rerenderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['two', 'three']));
    expect(activeTab()).toBe('two');
    h.activeId = 's1';
    await view.rerenderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['one']));
  });

  it('two sessions with the same asset each have their own tab and item', async () => {
    h.threads.s1 = [user(), said([asset('c1', 'A1')])];
    h.threads.s2 = [user(), said([asset('d1', 'A1')])];
    const view = renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['A1']));
    await userEvent.click(screen.getByRole('button', { name: 'Close A1' }));
    await waitFor(() => expect(stored('s1')?.closed).toEqual(['c1']));
    h.activeId = 's2';
    await view.rerenderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['A1']));
    expect(stored('s2')).toBeUndefined();
  });

  it('a stored item that fails to load: tabs still show, and nothing is written over it', async () => {
    h.failPrefRead = true;
    h.store.set('tabs:s1', { closed: ['c1'], order: [], active: null, extra: [], refined: {} });
    h.threads.s1 = [user(), said([search('c1', 'a')]), user(), said([search('c2', 'b')])];
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b']));
    await userEvent.click(screen.getByRole('button', { name: 'Close b' }));
    await waitFor(() => expect(tabNames()).toEqual(['a']));
    expect(h.put).not.toHaveBeenCalled();
    expect(stored()?.closed).toEqual(['c1']);
  });

  it('a hand-edited item with wrong types does not break the strip', async () => {
    h.store.set('tabs:s1', { closed: 'c1', order: [3], active: 9, extra: 'x', refined: [] });
    h.threads.s1 = [user(), said([search('c1', 'a')])];
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a']));
  });

  it('a failed write keeps the tabs on screen', async () => {
    h.failPrefWrite = true;
    h.threads.s1 = [user(), said([search('c1', 'a')]), user(), said([search('c2', 'b')])];
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b']));
    await userEvent.click(screen.getByRole('button', { name: 'Close b' }));
    await waitFor(() => expect(tabNames()).toEqual(['a']));
  });
});

describe("the agent's navigation actions open or focus a tab", () => {
  const act_ = async (action: Record<string, unknown>) => {
    await act(async () => h.applyAction!({ actionId: 'x', payload: {}, ...action }));
  };

  it('navigate to an asset opens its tab and does not leave the Space', async () => {
    renderAgents();
    await settled();
    await act_({ actionType: 'navigate', payload: { path: '/assets/A9' } });
    await waitFor(() => expect(tabNames()).toEqual(['A9']));
    expect(h.applyDefault).not.toHaveBeenCalled();
  });

  it('navigate to a search, apply_search_filter and open_drawer open tabs; repeats focus', async () => {
    const view = renderAgents();
    await append(view, user(), said([asset('c1', 'A1')]));
    await waitFor(() => expect(tabNames()).toEqual(['A1']));
    await act_({ actionType: 'navigate', payload: { target_path: '/search?q=harbour' } });
    await act_({ actionType: 'apply_search_filter', payload: { query: 'mayor' } });
    await waitFor(() => expect(tabNames()).toEqual(['A1', 'harbour', 'mayor']));
    await act_({ actionType: 'open_drawer', payload: { target: 'asset', id: 'A1' } });
    await waitFor(() => expect(activeTab()).toBe('A1'));
    expect(tabNames()).toHaveLength(3);
    expect(h.applyDefault).not.toHaveBeenCalled();
  });

  it('an action that is not a search or an asset goes the usual way', async () => {
    renderAgents();
    await settled();
    await act_({ actionType: 'apply_canvas_change_set', payload: {} });
    await act_({ actionType: 'navigate', payload: { path: '/collections/c1' } });
    expect(h.applyDefault).toHaveBeenCalledTimes(2);
  });
});

describe('session status and the unread marker', () => {
  it.each([
    ['running', 'RUNNING'],
    ['starting', 'RUNNING'],
    ['awaiting-input', 'NEEDS_INPUT'],
    ['awaiting-approval', 'NEEDS_INPUT'],
    ['awaiting-authorization', 'NEEDS_INPUT'],
    ['failed', 'FAILED'],
    ['outcome-unknown', 'FAILED'],
    ['completed', 'IDLE'],
    ['cancelled', 'IDLE'],
    ['partial', 'IDLE'],
  ])('a newest run %s shows %s, read from the server', async (run, label) => {
    h.runs = [
      { sessionId: 's2', status: run },
      { sessionId: 's2', status: 'failed' },
    ];
    renderAgents();
    const row = await screen.findByRole('button', { name: /^Election night/ });
    await waitFor(() => expect(row).toHaveTextContent(EN.STATUS[label]));
    expect(h.calls).toContain('GET agents/runs?pageSize=100&kind=chat');
  });

  it('a session with no run in the fetched page shows idle', async () => {
    h.runs = [{ sessionId: 'other', status: 'failed' }];
    renderAgents();
    const row = await screen.findByRole('button', { name: /^Festival coverage/ });
    await waitFor(() => expect(h.calls).toContain('GET agents/runs?pageSize=100&kind=chat'));
    expect(row).toHaveTextContent(EN.STATUS.IDLE);
  });

  it('the unread marker comes from the browser store', async () => {
    h.unread = ['s2'];
    renderAgents();
    const row = await screen.findByRole('button', { name: /^Election night/ });
    expect(within(row).getByRole('img', { name: EN.STATUS.UNREAD })).toBeInTheDocument();
    expect(
      within(screen.getByRole('button', { name: /^Festival coverage/ })).queryByRole('img')
    ).toBeNull();
  });
});

describe('deleting a session', () => {
  it('asks first, then deletes the session and its stored item', async () => {
    h.store.set('tabs:s2', { closed: [], order: [], active: null, extra: [], refined: {} });
    renderAgents();
    await chooseDelete('Election night');
    expect(h.actions.deleteSession).not.toHaveBeenCalled();
    await userEvent.click(await screen.findByRole('button', { name: EN.SESSIONS.DELETE_ACTION }));
    expect(h.actions.deleteSession).toHaveBeenCalledWith('s2');
    await waitFor(() => expect(h.store.has('tabs:s2')).toBe(false));
  });

  it('cancel deletes nothing', async () => {
    h.store.set('tabs:s2', { closed: [], order: [], active: null, extra: [], refined: {} });
    renderAgents();
    await chooseDelete('Election night');
    await userEvent.click(await screen.findByRole('button', { name: EN.SESSIONS.CANCEL }));
    expect(h.actions.deleteSession).not.toHaveBeenCalled();
    expect(h.store.has('tabs:s2')).toBe(true);
  });

  it('a session with no stored item deletes cleanly', async () => {
    renderAgents();
    await chooseDelete('Election night');
    await userEvent.click(await screen.findByRole('button', { name: EN.SESSIONS.DELETE_ACTION }));
    expect(h.actions.deleteSession).toHaveBeenCalledWith('s2');
    await waitFor(() =>
      expect(h.del).toHaveBeenCalledWith('me/spaces/agents/prefs/tabs%3As2', undefined, {
        expectedStatuses: [404],
      })
    );
  });
});

describe('the page tool is offered only while Agents is mounted', () => {
  it('registers results_refine on mount and removes it on unmount', async () => {
    const view = renderAgents();
    await waitFor(() =>
      expect(useFrontendToolRegistry.getState().handlers.results_refine).toBeDefined()
    );
    view.unmount();
    expect(useFrontendToolRegistry.getState().handlers.results_refine).toBeUndefined();
  });
});

// ------------------------------------------------------------------ fix pass (ticket 05 retest)

const conflict = () =>
  new ApiError({ status: 409, error: { code: 'CONFLICT', message: 'x' } } as never);
const settle = () =>
  act(async () => {
    await new Promise((r) => setTimeout(r, 30));
  });

describe('F1: the stored item is never overwritten by a copy not built from it', () => {
  it('PG1: a read that fails and later recovers merges the change into the loaded item', async () => {
    h.failPrefRead = true;
    h.store.set('tabs:s1', {
      closed: ['c1'],
      order: [],
      active: null,
      extra: [{ id: 'tab-x', q: 'kept' }],
      refined: {},
    });
    h.threads.s1 = [user(), said([search('c1', 'a')]), user(), said([search('c2', 'b')])];
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b']));
    await userEvent.click(screen.getByRole('button', { name: 'Close b' }));
    await waitFor(() => expect(tabNames()).toEqual(['a']));
    expect(h.puts).toEqual([]);
    h.failPrefRead = false;
    await act(async () => {
      await client.invalidateQueries();
    });
    await waitFor(() => expect(h.puts.length).toBeGreaterThan(0));
    const value = stored() as unknown as { closed: string[]; extra: { id: string }[] };
    expect(value.closed).toEqual(expect.arrayContaining(['c1', 'c2']));
    expect(value.extra.map((x) => x.id)).toEqual(['tab-x']);
    expect(tabNames()).toEqual(['kept']);
  });

  it('a read that keeps failing never writes', async () => {
    h.failPrefRead = true;
    h.threads.s1 = [user(), said([search('c1', 'a')]), user(), said([search('c2', 'b')])];
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b']));
    await userEvent.click(screen.getByRole('button', { name: 'Close b' }));
    await act(async () => {
      await client.invalidateQueries();
    });
    await settle();
    expect(h.puts).toEqual([]);
  });

  it('PG2: a refine answered while the item loads is replayed on the loaded item', async () => {
    let open!: () => void;
    h.gate = new Promise<void>((r) => (open = r));
    h.store.set('tabs:s1', { closed: ['c2'], order: [], active: null, extra: [], refined: {} });
    h.threads.s1 = [user(), said([search('c1', 'a')]), user(), said([search('c2', 'b')])];
    renderAgents();
    await waitFor(() =>
      expect(useFrontendToolRegistry.getState().handlers.results_refine).toBeDefined()
    );
    const answer = await callRefine('r1', { tab_id: 'c1' });
    expect(answer.refined).toBe(true);
    expect(h.puts).toEqual([]);
    await act(async () => {
      open();
    });
    await waitFor(() => expect(tabNames()).toEqual(['a']));
    await waitFor(() => expect(h.puts.length).toBe(1));
    expect(stored()).toMatchObject({ closed: ['c2'], refined: { r1: 'c1' } });
  });

  it('a navigation action while the item loads is replayed, and the stored tabs stay', async () => {
    let open!: () => void;
    h.gate = new Promise<void>((r) => (open = r));
    h.store.set('tabs:s1', {
      closed: [],
      order: [],
      active: null,
      extra: [{ id: 'x0', asset: 'A0' }],
      refined: {},
    });
    h.threads.s1 = [user(), said([search('c1', 'a')])];
    renderAgents();
    await waitFor(() => expect(h.applyAction).not.toBeNull());
    await act(async () => {
      h.applyAction!({
        actionId: 'n',
        actionType: 'open_drawer',
        payload: { target: 'asset', id: 'A9' },
      });
    });
    await act(async () => {
      open();
    });
    await waitFor(() => expect(tabNames()).toEqual(['a', 'A0', 'A9']));
    expect(activeTab()).toBe('A9');
  });
});

describe('F2: model text never reaches an API path unchecked (page)', () => {
  it.each([
    '/assets/..',
    '/assets/%2e%2e',
    '/assets/a%2Fb',
    '/assets/..%2F..%2Fusers',
    '/assets/a%3Fb%23c',
  ])('navigate to %s makes no tab, loads nothing and goes the usual way', async (path) => {
    renderAgents();
    await settled();
    await act(async () => {
      h.applyAction!({ actionId: 'n', actionType: 'navigate', payload: { path } });
    });
    expect(tabNames()).toEqual([]);
    expect(assetLoads()).toEqual([]);
    expect(h.applyDefault).toHaveBeenCalledTimes(1);
  });

  it('a get_asset call with a bad id makes no tab', async () => {
    h.threads.s1 = [user(), said([asset('c1', '../../users'), asset('c2', 'good-1')])];
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['good-1']));
    expect(new Set(assetLoads())).toEqual(new Set(['asset:good-1']));
  });

  it('a stored tab with a bad asset id is dropped on read', async () => {
    h.store.set('tabs:s1', {
      closed: [],
      order: [],
      active: null,
      extra: [
        { id: 'x1', asset: '../me/spaces' },
        { id: 'x2', request: { tool: 'get_asset', args: { asset_id: 'a/b' } } },
        { id: 'x3', asset: 'fine' },
      ],
      refined: {},
    });
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['fine']));
  });

  it('a search result with a bad asset id gets no card', async () => {
    h.post.mockImplementation(async () => ({
      data: {
        items: [
          { documentKind: 'asset', assetId: '../x', title: 'bad row' },
          { documentKind: 'asset', assetId: 'ok-1', title: 'good row' },
        ],
      },
    }));
    h.threads.s1 = [user(), said([search('c1', 'a')])];
    renderAgents();
    await screen.findByText('good row');
    expect(screen.queryByText('bad row')).toBeNull();
    expect(screen.getByRole('article', { name: 'good row' })).toBeInTheDocument();
  });
});

describe('F4: a request too large to store goes the usual way', () => {
  it('apply_search_filter with a 2000-character query opens no tab and calls the default', async () => {
    h.threads.s1 = [user(), said([search('c1', 'a')])];
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a']));
    await act(async () => {
      h.applyAction!({
        actionId: 'n',
        actionType: 'apply_search_filter',
        payload: { query: 'q'.repeat(2000) },
      });
    });
    expect(tabNames()).toEqual(['a']);
    expect(h.applyDefault).toHaveBeenCalledTimes(1);
  });
});

describe('F6: the first non-empty snapshot is the baseline', () => {
  it('PG9: empty and ready first, then restoring, then the history: the stored active tab stays', async () => {
    h.store.set('tabs:s1', { closed: ['c2'], order: [], active: 'c1', extra: [], refined: {} });
    h.threads.s1 = [];
    const view = renderAgents();
    await settled();
    h.ready = false;
    await view.rerenderAgents();
    h.threads.s1 = [
      user(),
      said([search('c1', 'a')]),
      user(),
      said([search('c2', 'b')]),
      user(),
      said([search('c3', 'c')]),
    ];
    h.ready = true;
    await view.rerenderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'c']));
    await settle();
    expect(activeTab()).toBe('a');
    expect(h.puts).toEqual([]);
  });

  it('U05: part of the history while not ready, then all of it ready: stored active kept, no write', async () => {
    h.store.set('tabs:s1', { closed: [], order: [], active: 'c1', extra: [], refined: {} });
    const full = [
      user(),
      said([search('c1', 'a')]),
      user(),
      said([search('c2', 'b')]),
      user(),
      said([search('c3', 'c')]),
    ];
    h.threads.s1 = full.slice(0, 2);
    h.ready = false;
    const view = renderAgents();
    await settle();
    h.threads.s1 = full;
    h.ready = true;
    await view.rerenderAgents();
    await waitFor(() => expect(activeTab()).toBe('a'));
    await settle();
    expect(h.puts).toEqual([]);
  });

  it('a first live result in a new session is shown and active', async () => {
    const view = renderAgents();
    await settled();
    await append(view, user(), said([search('c1', 'first')]));
    await waitFor(() => expect(activeTab()).toBe('first'));
  });
});

describe('F7: a refused write shows one notice; the strip keeps working', () => {
  it('a 409 on write shows the notice once, in English', async () => {
    h.putHook = () => {
      throw conflict();
    };
    h.threads.s1 = [
      user(),
      said([search('c1', 'a')]),
      user(),
      said([search('c2', 'b')]),
      user(),
      said([search('c3', 'c')]),
    ];
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c']));
    await userEvent.click(screen.getByRole('button', { name: 'Close c' }));
    expect(await screen.findByText(EN.RESULTS.NOT_SAVED)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Close b' }));
    await waitFor(() => expect(tabNames()).toEqual(['a']));
    expect(screen.getAllByText(EN.RESULTS.NOT_SAVED)).toHaveLength(1);
  });

  it('another write failure shows no notice', async () => {
    h.failPrefWrite = true;
    h.threads.s1 = [user(), said([search('c1', 'a')]), user(), said([search('c2', 'b')])];
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b']));
    await userEvent.click(screen.getByRole('button', { name: 'Close b' }));
    await settle();
    expect(screen.queryByText(EN.RESULTS.NOT_SAVED)).toBeNull();
  });

  it('the notice has a French text', () => {
    expect(readLocale('fr').RESULTS.NOT_SAVED).toBeTruthy();
    expect(readLocale('fr').RESULTS.NOT_SAVED).not.toBe(EN.RESULTS.NOT_SAVED);
  });
});

describe('F8: no write when nothing changed; the last write wins', () => {
  it('selecting the tab that is already active writes nothing', async () => {
    h.store.set('tabs:s1', { closed: [], order: [], active: 'c2', extra: [], refined: {} });
    h.threads.s1 = [user(), said([search('c1', 'a')]), user(), said([search('c2', 'b')])];
    renderAgents();
    await waitFor(() => expect(activeTab()).toBe('b'));
    await userEvent.click(screen.getByRole('tab', { name: 'b' }));
    await settle();
    expect(h.puts).toEqual([]);
  });

  it('two changes while the first write is in flight end with the second on the server', async () => {
    let release!: () => void;
    const first = new Promise<void>((r) => (release = r));
    let n = 0;
    h.putHook = async () => {
      if (n++ === 0) await first;
    };
    h.threads.s1 = [
      user(),
      said([search('c1', 'a')]),
      user(),
      said([search('c2', 'b')]),
      user(),
      said([search('c3', 'c')]),
    ];
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b', 'c']));
    await userEvent.click(screen.getByRole('button', { name: 'Close c' }));
    await userEvent.click(screen.getByRole('button', { name: 'Close b' }));
    await act(async () => {
      release();
    });
    await waitFor(() => expect(stored()?.closed).toEqual(['c3', 'c2']));
    await settle();
    expect(stored()?.closed).toEqual(['c3', 'c2']);
    expect(h.puts[h.puts.length - 1]?.[1]).toMatchObject({ closed: ['c3', 'c2'] });
  });
});

describe('breaks the first tests missed (page)', () => {
  it('U02: an empty history does not prune the stored item', async () => {
    h.store.set('tabs:s1', {
      closed: [],
      order: [],
      active: null,
      extra: [
        { id: 'x1', asset: 'A1' },
        { id: 'x2', asset: 'A2' },
      ],
      refined: { r1: 'c1' },
    });
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['A1', 'A2']));
    await userEvent.click(screen.getByRole('tab', { name: 'A1' }));
    await waitFor(() => expect(h.puts.length).toBe(1));
    expect(stored()).toMatchObject({ refined: { r1: 'c1' } });
    expect(stored()?.extra).toHaveLength(2);
  });

  it('U03: two tabs opened in the same millisecond get two ids', async () => {
    const spy = vi.spyOn(Date, 'now').mockReturnValue(1_700_000_000_000);
    h.threads.s1 = [user(), said([search('c1', 'a')])];
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a']));
    await act(async () => {
      h.applyAction!({
        actionId: '1',
        actionType: 'apply_search_filter',
        payload: { query: 'one' },
      });
      h.applyAction!({
        actionId: '2',
        actionType: 'apply_search_filter',
        payload: { query: 'two' },
      });
    });
    spy.mockRestore();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'one', 'two']));
    await waitFor(() => expect(stored()?.extra).toHaveLength(2));
    const ids = (stored()?.extra as { id: string }[]).map((x) => x.id);
    expect(new Set(ids).size).toBe(2);
  });

  it('U04: writes go through the caps (45 asset tabs opened, at most MAX_EXTRA stored)', async () => {
    h.threads.s1 = [user(), said([search('c1', 'a')])];
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a']));
    await act(async () => {
      for (let i = 0; i < 45; i++)
        h.applyAction!({
          actionId: `${i}`,
          actionType: 'open_drawer',
          payload: { target: 'asset', id: `asset-${i}` },
        });
    });
    await waitFor(() => expect((stored()?.extra ?? []).length).toBe(40));
    expect((stored()?.extra as { asset: string }[])[0].asset).toBe('asset-5');
  });

  it('U04b: writes go through the caps (45 tabs closed, at most MAX_CLOSED ids stored)', async () => {
    const turns: Message[] = [];
    for (let i = 1; i <= 46; i++) turns.push(user(), said([search(`c${i}`, `t${i}`)]));
    h.threads.s1 = turns;
    renderAgents();
    await waitFor(() => expect(activeTab()).toBe('t46'));
    // The close buttons are looked up inside the tab strip, not in the whole page: a role query
    // walks every node it is given, and the page now holds the session list, the title bar and the
    // panel as well. Each press is still a real click on the real close button of that tab.
    const tablist = strip()!;
    for (let i = 46; i > 1; i--) {
      await userEvent.click(within(tablist).getByRole('button', { name: `Close t${i}` }));
    }
    await waitFor(() => expect(stored()?.closed).toHaveLength(40));
    expect(stored()?.closed[39]).toBe('c2');
    // The known cost of the cap: the five oldest closes are forgotten, so those tabs are open.
    expect(tabNames()).toEqual(['t1', 't42', 't43', 't44', 't45', 't46']);
  });

  it('U06: a closed tab that a later turn refines reopens and is active', async () => {
    const view = renderAgents();
    await append(view, user(), said([search('c1', 'a')]), user(), said([search('c2', 'b')]));
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b']));
    await userEvent.click(screen.getByRole('button', { name: 'Close a' }));
    await waitFor(() => expect(tabNames()).toEqual(['b']));
    await append(view, user(), {
      id: 'mr',
      role: 'assistant',
      calls: [
        {
          id: 'r1',
          name: 'results_refine',
          args: { tab_id: 'c1' },
          result: { refined: true, tab_id: 'c1' },
        },
        search('c3', 'a again'),
      ],
    });
    await waitFor(() => expect(tabNames()).toEqual(['a again', 'b']));
    expect(activeTab()).toBe('a again');
  });

  it('I01: a click on a message with two tabs focuses the last one', async () => {
    const view = renderAgents();
    await append(
      view,
      user(),
      said([search('c1', 'a'), asset('c2', 'A1')], 'mm'),
      user(),
      said([search('c3', 'z')])
    );
    await waitFor(() => expect(activeTab()).toBe('z'));
    await userEvent.click(screen.getByTestId('msg-mm'));
    await waitFor(() => expect(activeTab()).toBe('A1'));
  });

  it('I02: deleting the open session leaves its URL', async () => {
    renderAgents();
    await chooseDelete('Festival coverage');
    await userEvent.click(await screen.findByRole('button', { name: EN.SESSIONS.DELETE_ACTION }));
    expect(h.navigate).toHaveBeenCalledWith('');
  });

  it('I04: the page tool answers from the tabs on screen now, not from the first render', async () => {
    const view = renderAgents();
    await settled();
    await append(view, user(), said([search('c9', 'late')]));
    await waitFor(() => expect(tabNames()).toEqual(['late']));
    expect(await callRefine('r1', { tab_id: 'c9' })).toMatchObject({ refined: true, tab_id: 'c9' });
  });

  it('A01: a refined tab shows the new results, not the old ones', async () => {
    const view = renderAgents();
    await append(view, user(), said([search('c1', 'old')]));
    await screen.findByText('old clip 1');
    await append(view, user(), {
      id: 'mr',
      role: 'assistant',
      calls: [
        {
          id: 'r1',
          name: 'results_refine',
          args: { tab_id: 'c1' },
          result: { refined: true, tab_id: 'c1' },
        },
        search('c2', 'new'),
      ],
    });
    await screen.findByText('new clip 1');
    expect(screen.queryByText('old clip 1')).toBeNull();
  });

  it('A02: a search tab posts every argument of the call', async () => {
    const view = renderAgents();
    const args = { q: 'x', pageSize: 5, filters: { values: { 'asset.assetType': ['Video'] } } };
    await append(view, user(), said([{ id: 'c1', name: 'search_assets', args }]));
    await waitFor(() => expect(searches()).toEqual([`POST search ${JSON.stringify(args)}`]));
  });
});

// ------------------------------------------------------- joined with ticket 11 (and 03)

describe('held changes: order, after a failed refetch, and dropped on leave', () => {
  const two = () => {
    h.threads.s1 = [user(), said([search('c1', 'a')]), user(), said([search('c2', 'b')])];
  };
  const recover = async () => {
    h.failPrefRead = false;
    await act(async () => {
      await client.invalidateQueries();
    });
  };
  const closeBtn = (n: string) =>
    userEvent.click(screen.getByRole('button', { name: `Close ${n}` }));

  it('M28: two held changes are both replayed, in one write', async () => {
    h.failPrefRead = true;
    h.store.set('tabs:s1', { closed: ['old'], order: [], active: null, extra: [], refined: {} });
    two();
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b']));
    await closeBtn('b');
    await closeBtn('a');
    expect(h.puts).toEqual([]);
    await recover();
    await waitFor(() => expect(h.puts.length).toBeGreaterThan(0));
    expect(stored()!.closed).toEqual(expect.arrayContaining(['c1', 'c2']));
    expect(h.puts.length).toBe(1);
  });

  it('M05: held changes replay in the order they were made (select a, then close a)', async () => {
    h.failPrefRead = true;
    two();
    renderAgents();
    await waitFor(() => expect(activeTab()).toBe('b'));
    await userEvent.click(screen.getByRole('tab', { name: 'a' }));
    await waitFor(() => expect(activeTab()).toBe('a'));
    await closeBtn('a');
    await waitFor(() => expect(tabNames()).toEqual(['b']));
    await recover();
    await waitFor(() => expect(h.puts.length).toBe(1));
    expect(stored()!.closed).toEqual(['c1']);
    expect(stored()!.active).toBe('c2');
    expect(tabNames()).toEqual(['b']);
  });

  it('M09: after a read worked once, a change made while a refetch fails is written', async () => {
    h.store.set('tabs:s1', { closed: [], order: [], active: null, extra: [], refined: {} });
    two();
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b']));
    await closeBtn('b');
    await waitFor(() => expect(h.puts.length).toBe(1));
    h.failPrefRead = true;
    await act(async () => {
      await client.invalidateQueries();
    });
    await settle();
    await closeBtn('a');
    await waitFor(() => expect(h.puts.length).toBe(2));
    expect([...stored()!.closed].sort()).toEqual(['c1', 'c2']);
  });

  it('a change held when the user switches chat is dropped, and nothing is written', async () => {
    let open!: () => void;
    h.gate = new Promise<void>((r) => (open = r));
    h.store.set('tabs:s1', { closed: ['c9'], order: [], active: null, extra: [], refined: {} });
    two();
    renderAgents();
    await waitFor(() =>
      expect(useFrontendToolRegistry.getState().handlers.results_refine).toBeDefined()
    );
    await callRefine('r1', { tab_id: 'c1' });
    h.activeId = 's2';
    h.threads.s2 = [];
    await act(async () => h.bump());
    await act(async () => open());
    await settle();
    expect(h.puts).toEqual([]);
    expect(stored('s1')).toEqual({
      closed: ['c9'],
      order: [],
      active: null,
      extra: [],
      refined: {},
    });
    expect(stored('s2')).toBeUndefined();
  });

  it('a change held when the user leaves Agents is dropped, and nothing is written', async () => {
    h.failPrefRead = true;
    two();
    const view = renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b']));
    await closeBtn('b');
    view.unmount();
    await recover();
    await settle();
    expect(h.puts).toEqual([]);
  });
});

describe('a tenant switch (ticket 03 clears the query cache and the active chat)', () => {
  it('no tab of the old tenant shows after the switch', async () => {
    h.store.set('tabs:s1', { closed: [], order: [], active: null, extra: [], refined: {} });
    h.threads.s1 = [user(), said([search('c1', 'old tenant search')])];
    h.runs = [{ sessionId: 's1', status: 'running' }];
    const view = renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['old tenant search']));
    // What useTenantSwitch does: queryClient.clear(), then clearActiveSession().
    h.runs = [];
    await act(async () => {
      client.clear();
    });
    h.activeId = null;
    await view.rerenderAgents();
    await waitFor(() => expect(strip()).toBeNull());
    expect(screen.queryByText('old tenant search')).toBeNull();
    expect(screen.queryByText('old tenant search clip 1')).toBeNull();
    await act(async () => {
      await client.invalidateQueries();
    });
    const row = screen.getByRole('button', { name: /^Election night/ });
    await waitFor(() => expect(row).toHaveTextContent(EN.STATUS.IDLE));
  });

  it('a tab write still on its way holds the switch until it lands (in-flight work)', async () => {
    let release!: () => void;
    const slow = new Promise<void>((r) => (release = r));
    h.putHook = () => slow;
    h.store.set('tabs:s1', { closed: [], order: [], active: null, extra: [], refined: {} });
    h.threads.s1 = [user(), said([search('c1', 'a')]), user(), said([search('c2', 'b')])];
    renderAgents();
    await waitFor(() => expect(tabNames()).toEqual(['a', 'b']));
    await userEvent.click(screen.getByRole('button', { name: 'Close b' }));
    await waitFor(() => expect(hasInFlightWork()).toBe(true));
    let drained = false;
    const drain = drainInFlightWork(5_000).then((ok) => {
      drained = ok;
    });
    await settle();
    expect(drained).toBe(false);
    await act(async () => {
      release();
      await drain;
    });
    expect(drained).toBe(true);
    expect(stored()?.closed).toEqual(['c2']);
    await waitFor(() => expect(hasInFlightWork()).toBe(false));
  });
});
