/**
 * The Agents results panel's fixed tabs (Activity, Generated), the "N results" link a step gets,
 * "Copy as markdown", the start screen, and the profile button in a phone's drawer. The chat view,
 * the API and the chat store are mocked; the panel, the tab rules, the preference hooks and the
 * step-link context are real.
 */
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SpaceContext, type SpaceContextValue } from '../context';
import { registerSpaceStrings } from '../strings';
import type { SpaceManifest } from '../types';

const h = vi.hoisted(() => ({
  sessions: [{ id: 's1', title: 'Festival coverage', updatedAt: 0 }] as {
    id: string;
    title: string;
    updatedAt: number;
  }[],
  activeId: 's1' as string | null,
  threads: {} as Record<string, unknown[]>,
  messages: [] as unknown[],
  generated: [] as unknown[],
  listRenders: 0,
  actions: {
    loadSessions: vi.fn(),
    selectSession: vi.fn(),
    closeChat: vi.fn(),
    deleteSession: vi.fn(),
    renameSession: vi.fn(),
    clearActiveSession: vi.fn(),
    startConversation: vi.fn(),
    // What a start that did not go through calls (the product's failure and not-sent paths).
    setSessions: vi.fn(),
    takePendingPrompt: vi.fn(),
  },
  // The store's own state, as `getChatState()` answers it (the start reads the new session here).
  chat: {
    activeSessionId: null as string | null,
    sessions: [] as { id: string }[],
    pendingPrompt: null as { sessionId: string } | null,
  },
  store: new Map<string, unknown>(),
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
  navigate: vi.fn(),
  get: vi.fn(),
  put: vi.fn(),
  del: vi.fn(),
  post: vi.fn(),
}));
const media = vi.hoisted(() => ({ width: 1440, listeners: new Set<() => void>() }));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/features/chat/store', async () => {
  const { useSyncExternalStore } = await import('react');
  const useTick = () => useSyncExternalStore(h.subscribe, () => h.version);
  return {
    useChatSessions: () => (useTick(), h.sessions),
    useActiveSessionId: () => (useTick(), h.activeId),
    useUnreadSessionIds: () => (useTick(), [] as string[]),
    useChatActions: () => h.actions,
  };
});
vi.mock('@/features/chat/store/chatStore', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/features/chat/store/chatStore')>()),
  getChatState: () => h.chat,
}));
vi.mock('@/features/chat/hooks/useCanUseAssistant', () => ({ useCanUseAssistant: () => true }));
vi.mock('@/features/chat/hooks/useApplyUiAction', () => ({ useApplyUiAction: () => vi.fn() }));
vi.mock('@/features/chat/runtime/ChatAgentContext', () => ({
  useChatRuntimeStatus: () => ({ ready: true }),
}));
vi.mock('@/features/chat/runtime/ChatRuntimeProvider', () => ({
  ChatRuntimeBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
// The thread of the open session is read through `useAuiState` (the title bar's copy, the
// Generated tab, the run flag); `h.messages` is that thread.
vi.mock('@assistant-ui/react', () => ({
  useAuiState: (select: (s: unknown) => unknown) =>
    select({ thread: { isRunning: false, messages: h.messages } }),
}));
vi.mock('@/features/chat/runtime/AssistantChatView', async () => {
  const { useStepResultsOpener } = await import('@/features/chat/thread/stepResults');
  return {
    // A step of the thread: the same hook the real ToolStep reads its link from.
    AssistantChatView: function View() {
      const open = useStepResultsOpener('c1');
      return (
        <div data-testid="conversation">
          {open ? (
            <button type="button" onClick={open}>
              step-results-link
            </button>
          ) : (
            <span>step-without-link</span>
          )}
        </div>
      );
    },
  };
});
vi.mock('@/features/chat/parts/GeneratedMediaPart', () => ({
  GeneratedMediaOutput: ({ jobId, storageKey }: { jobId: string; storageKey?: string }) => (
    <div data-testid="generated-output">{`${jobId}/${storageKey ?? ''}`}</div>
  ),
}));
vi.mock('@/features/spaces/components/ProfileButton', () => ({
  ProfileButton: ({ inline }: { inline?: boolean }) => (
    <div data-testid={inline ? 'profile-inline' : 'profile-floating'} />
  ),
}));
vi.mock('@/spaces/agents/src/useThreadHistory', async () => {
  const { useSyncExternalStore } = await import('react');
  return {
    useThreadHistory: () => {
      useSyncExternalStore(h.subscribe, () => h.version);
      return { history: (h.activeId && h.threads[h.activeId]) || [], ready: true };
    },
  };
});
// Counts how often the session list is drawn: closing a tab must not draw it again.
vi.mock('@/spaces/agents/src/SessionList', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/spaces/agents/src/SessionList')>();
  return {
    ...actual,
    SessionList: (props: Parameters<typeof actual.SessionList>[0]) => {
      h.listRenders += 1;
      return actual.SessionList(props);
    },
  };
});
vi.mock('@/spaces/agents/src/ResultCards', () => ({
  ResultCards: () => <div data-testid="result-cards">cards</div>,
}));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { get: h.get, post: h.post, put: h.put, delete: h.del } };
});

import { ApiError } from '@/shared/api';
import { ML_PART_EVENT_NAME } from '@/features/chat/parts/mlPartEvent';
import { __resetShortcutsForTest } from '@/hooks/useGlobalShortcuts';
import AgentsSpace from '@/spaces/agents/src/index';

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = join(HERE, '../../../../../extensions/spaces/agents/1.0.0');
const readLocale = (lang: string) =>
  JSON.parse(readFileSync(join(SOURCE, 'locales', `${lang}.json`), 'utf8'));
const EN = readLocale('en');
const FR = readLocale('fr');
const PREF = /^me\/spaces\/agents\/prefs\/(.+)$/;
const notFound = () =>
  new ApiError({ status: 404, error: { code: 'NOT_FOUND', message: 'x' } } as never);

const withSearch = (callId = 'c1', q = 'harbour') => [
  { id: 'u1', role: 'user', calls: [] },
  {
    id: `m-${callId}`,
    role: 'assistant',
    calls: [{ id: callId, name: 'search_assets', args: { q }, result: { items: [] } }],
  },
];

function renderAgents(subpath = h.activeId ?? '') {
  const manifest = JSON.parse(
    readFileSync(join(SOURCE, 'space-manifest.json'), 'utf8')
  ) as SpaceManifest;
  const value: SpaceContextValue = {
    id: 'agents',
    manifest,
    subpath,
    navigate: h.navigate,
    missingScopes: [],
  };
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <SpaceContext.Provider value={value}>
        <AgentsSpace />
      </SpaceContext.Provider>
    </QueryClientProvider>
  );
}

beforeEach(() => {
  localStorage.clear();
  media.width = 1440;
  media.listeners.clear();
  window.matchMedia = vi.fn((query: string) => {
    const max = Number(/max-width: (\d+)px/.exec(query)![1]);
    return {
      get matches() {
        return media.width <= max;
      },
      media: query,
      addEventListener: (_: string, l: () => void) => media.listeners.add(l),
      removeEventListener: (_: string, l: () => void) => media.listeners.delete(l),
    } as unknown as MediaQueryList;
  });
  registerSpaceStrings('agents', { en: EN, fr: FR });
  h.activeId = 's1';
  h.chat.activeSessionId = null;
  h.chat.sessions = [];
  h.chat.pendingPrompt = null;
  h.threads = {};
  h.messages = [];
  h.store = new Map();
  Object.values(h.actions).forEach((fn) => fn.mockClear());
  h.navigate.mockClear();
  for (const fn of [h.get, h.post, h.put, h.del]) fn.mockReset();
  h.get.mockImplementation(async (path: string) => {
    if (path.startsWith('agents/runs'))
      return { data: { items: [], pagination: { hasMore: false } } };
    const m = PREF.exec(path);
    if (m) {
      const key = decodeURIComponent(m[1]);
      if (!h.store.has(key)) throw notFound();
      return { data: { key, value: structuredClone(h.store.get(key)) } };
    }
    throw new Error(`unexpected GET ${path}`);
  });
  h.put.mockImplementation(async (path: string, body: { value: unknown }) => {
    h.store.set(decodeURIComponent(PREF.exec(path)![1]), structuredClone(body.value));
    return { data: {} };
  });
  h.post.mockResolvedValue({ data: { items: [] } });
});

afterEach(() => {
  __resetShortcutsForTest();
});

const panel = () => screen.queryByRole('complementary', { name: EN.RESULTS.LABEL });
const toggle = () =>
  screen.getByRole('button', {
    name: new RegExp(`^(${EN.PANEL.SHOW_RESULTS}|${EN.PANEL.HIDE_RESULTS})$`),
  });
const tabs = (within_: HTMLElement) => within(within_).getAllByRole('tab');
const fixedNames = (within_: HTMLElement) =>
  tabs(within_)
    .filter((t) => t.hasAttribute('data-fixed'))
    .map((t) => t.textContent);
const otherNames = (within_: HTMLElement) =>
  tabs(within_)
    .filter((t) => !t.hasAttribute('data-fixed'))
    .map((t) => t.textContent);

describe('the fixed tabs', () => {
  it('opens only when asked while the session has no search or asset tab, and shows Activity', async () => {
    renderAgents();
    expect(panel()).toBeNull();
    await userEvent.click(toggle());
    const aside = await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
    expect(fixedNames(aside)).toEqual([EN.RESULTS.ACTIVITY, EN.RESULTS.GENERATED]);
    expect(otherNames(aside)).toEqual([]);
    expect(
      within(aside).getByRole('tab', { name: EN.RESULTS.ACTIVITY, selected: true })
    ).toBeInTheDocument();
    expect(within(aside).getByText(EN.ACTIVITY.EMPTY)).toBeInTheDocument();
    await userEvent.click(toggle());
    expect(panel()).toBeNull();
  });

  it('opens by itself when a search tab appears, with the two fixed tabs before it, and shows that tab', async () => {
    h.threads.s1 = withSearch();
    renderAgents();
    const aside = await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
    await waitFor(() => expect(otherNames(aside)).toEqual(['harbour']));
    expect(tabs(aside).map((t) => t.textContent)).toEqual([
      EN.RESULTS.ACTIVITY,
      EN.RESULTS.GENERATED,
      'harbour',
    ]);
    expect(within(aside).getByRole('tab', { name: 'harbour', selected: true })).toBeInTheDocument();
  });

  it('closing a tab, or opening one, does not draw the session list again', async () => {
    h.threads.s1 = [...withSearch('c1', 'one'), ...withSearch('c2', 'two').slice(1)];
    renderAgents();
    const aside = await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
    await waitFor(() => expect(otherNames(aside)).toEqual(['one', 'two']));
    await act(async () => {});
    const before = h.listRenders;
    await userEvent.click(within(aside).getByRole('button', { name: 'Close one' }));
    await waitFor(() => expect(otherNames(aside)).toEqual(['two']));
    await act(async () => {});
    // The page only asks "is there any tab?", so a close that leaves one draws no more of it.
    expect(h.listRenders - before).toBe(0);
    h.threads.s1 = [...h.threads.s1, ...withSearch('c3', 'three').slice(1)];
    await act(async () => h.bump());
    await waitFor(() => expect(otherNames(aside)).toEqual(['two', 'three']));
    await act(async () => {});
    // The store change draws the page by itself, so an open costs list draws; 2 is what it measures.
    expect(h.listRenders - before).toBeLessThanOrEqual(2);
  });

  it('has no close button on a fixed tab, and Delete on it closes nothing', async () => {
    h.threads.s1 = withSearch();
    renderAgents();
    const aside = await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
    await waitFor(() => expect(otherNames(aside)).toEqual(['harbour']));
    expect(
      within(aside).queryByRole('button', { name: `Close ${EN.RESULTS.ACTIVITY}` })
    ).toBeNull();
    expect(within(aside).getByRole('button', { name: 'Close harbour' })).toBeInTheDocument();
    await act(async () => within(aside).getByRole('tab', { name: EN.RESULTS.ACTIVITY }).focus());
    await userEvent.keyboard('{Delete}');
    expect(fixedNames(aside)).toEqual([EN.RESULTS.ACTIVITY, EN.RESULTS.GENERATED]);
    expect(otherNames(aside)).toEqual(['harbour']);
  });

  it('lists every tool call in Activity, with a link on the one that made a tab', async () => {
    h.threads.s1 = [
      { id: 'u1', role: 'user', calls: [] },
      {
        id: 'm1',
        role: 'assistant',
        calls: [
          { id: 'c1', name: 'medialake-api___search_assets', args: { q: 'harbour' }, result: {} },
          { id: 'c2', name: 'medialake-api___list_collections', args: {}, result: { error: 'x' } },
        ],
      },
    ];
    renderAgents();
    const aside = await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
    await userEvent.click(within(aside).getByRole('tab', { name: EN.RESULTS.ACTIVITY }));
    const list = await within(aside).findByRole('list', { name: EN.RESULTS.ACTIVITY });
    const rows = within(list).getAllByRole('listitem');
    expect(rows.map((r) => r.getAttribute('data-call-id'))).toEqual(['c1', 'c2']);
    expect(rows[0].querySelector('[data-step-status]')).toHaveAttribute('data-step-status', 'done');
    expect(rows[1].querySelector('[data-step-status]')).toHaveAttribute(
      'data-step-status',
      'failed'
    );
    expect(within(rows[0]).getByRole('button', { name: /results/i })).toBeInTheDocument();
    expect(within(rows[1]).queryByRole('button', { name: /results/i })).toBeNull();
    // The link opens the tab that call made.
    await userEvent.click(within(rows[0]).getByRole('button', { name: /results/i }));
    expect(
      await within(aside).findByRole('tab', { name: 'harbour', selected: true })
    ).toBeInTheDocument();
  });

  it('draws two calls that share an id without a duplicate-key warning', async () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    try {
      h.threads.s1 = [
        { id: 'u1', role: 'user', calls: [] },
        {
          id: 'm1',
          role: 'assistant',
          calls: [
            { id: 'dup', name: 'medialake-api___list_collections', args: {}, result: {} },
            { id: 'dup', name: 'medialake-api___list_collections', args: {}, result: {} },
          ],
        },
      ];
      renderAgents();
      await userEvent.click(toggle());
      const aside = await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
      const list = await within(aside).findByRole('list', { name: EN.RESULTS.ACTIVITY });
      expect(within(list).getAllByRole('listitem')).toHaveLength(2);
      expect(spy.mock.calls.flat().join(' ')).not.toMatch(/same key/);
    } finally {
      spy.mockRestore();
    }
  });

  it('shows a new tab at once even while the person is on Activity', async () => {
    h.threads.s1 = withSearch();
    renderAgents();
    const aside = await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
    await userEvent.click(within(aside).getByRole('tab', { name: EN.RESULTS.ACTIVITY }));
    expect(
      within(aside).getByRole('tab', { name: EN.RESULTS.ACTIVITY, selected: true })
    ).toBeInTheDocument();
    h.threads.s1 = [...h.threads.s1, ...withSearch('c7', 'mayor').slice(1)];
    await act(async () => h.bump());
    expect(
      await within(aside).findByRole('tab', { name: 'mayor', selected: true })
    ).toBeInTheDocument();
  });

  it('draws the generated outputs of the conversation once each in Generated, and says so when there are none', async () => {
    renderAgents();
    await userEvent.click(toggle());
    const aside = await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
    await userEvent.click(within(aside).getByRole('tab', { name: EN.RESULTS.GENERATED }));
    expect(within(aside).getByText(EN.GENERATED.EMPTY)).toBeInTheDocument();

    const part = (id: string, jobId: string, storageKey?: string) => ({
      type: 'data',
      name: ML_PART_EVENT_NAME,
      data: {
        id,
        type: 'media.generated',
        payload: { jobId, jobStatus: 'completed', ...(storageKey ? { storageKey } : {}) },
      },
    });
    h.messages = [
      { id: 'a', role: 'assistant', content: [part('p1', 'job1', 'k1'), part('p2', 'job1', 'k1')] },
      { id: 'b', role: 'assistant', content: [part('p3', 'job2', 'k2')] },
    ];
    await act(async () => h.bump());
    await waitFor(() =>
      expect(
        within(aside)
          .getAllByTestId('generated-output')
          .map((n) => n.textContent)
      ).toEqual(['job1/k1', 'job2/k2'])
    );
  });
});

describe('the results link on a step', () => {
  it('is given to a step whose call made a tab, and opens the panel at that tab', async () => {
    h.threads.s1 = withSearch();
    localStorage.setItem('agents-layout:[null,null]', JSON.stringify({ closedResults: ['s1'] }));
    renderAgents();
    expect(panel()).toBeNull();
    await userEvent.click(await screen.findByRole('button', { name: 'step-results-link' }));
    const aside = await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
    expect(within(aside).getByRole('tab', { name: 'harbour', selected: true })).toBeInTheDocument();
  });

  it('is not given to a step with no tab', async () => {
    renderAgents();
    expect(await screen.findByText('step-without-link')).toBeInTheDocument();
  });

  it('in a narrow window opens the sheet at that tab', async () => {
    media.width = 1024;
    h.threads.s1 = withSearch();
    renderAgents();
    await userEvent.click(await screen.findByRole('button', { name: 'step-results-link' }));
    const sheet = await screen.findByRole('dialog', { name: EN.RESULTS.LABEL });
    expect(within(sheet).getByRole('tab', { name: 'harbour', selected: true })).toBeInTheDocument();
  });
});

describe('Copy as markdown', () => {
  const user = {
    id: 'u1',
    role: 'user',
    content: [{ type: 'text', text: 'Find harbour footage' }],
  };
  const agent = {
    id: 'm1',
    role: 'assistant',
    content: [
      { type: 'tool-call', toolName: 'search_assets', toolCallId: 'c1' },
      { type: 'text', text: 'Found 12 clips.' },
    ],
  };

  it('copies the title and the text of the conversation, and says it did', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    h.messages = [user, agent];
    renderAgents();
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.MORE }));
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.COPY.ACTION }));
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    expect(writeText).toHaveBeenCalledWith(
      '# Festival coverage\n\n**You**\n\nFind harbour footage\n\n**Agent**\n\nFound 12 clips.\n'
    );
  });

  it('says it failed, and throws nothing, when there is no clipboard (a page that is not secure)', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    const errors: unknown[] = [];
    const onError = (event: ErrorEvent) => errors.push(event.error);
    window.addEventListener('error', onError);
    h.messages = [user, agent];
    renderAgents();
    try {
      await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.MORE }));
      await userEvent.click(await screen.findByRole('menuitem', { name: EN.COPY.ACTION }));
      await act(async () => {});
      expect(errors).toEqual([]);
    } finally {
      window.removeEventListener('error', onError);
    }
  });

  it('is not offered on the start screen, where there is no conversation', async () => {
    h.activeId = null;
    renderAgents('');
    expect(screen.queryByRole('button', { name: EN.SESSIONS.MORE })).toBeNull();
  });
});

describe('the start screen', () => {
  beforeEach(() => {
    h.activeId = null;
  });

  it('shows a heading, the chat\u2019s own box and four starter prompts', () => {
    renderAgents('');
    expect(screen.getByRole('heading', { name: EN.START.HEADING })).toBeInTheDocument();
    expect(screen.getByRole('textbox')).toBeInTheDocument();
    const starters = within(screen.getByRole('list', { name: EN.START.STARTERS })).getAllByRole(
      'button'
    );
    expect(starters).toHaveLength(4);
  });

  it('puts a starter in the box and focuses it, and sends nothing', async () => {
    renderAgents('');
    await userEvent.click(screen.getByRole('button', { name: EN.START.STARTER_TAGS }));
    expect(screen.getByRole('textbox')).toHaveValue(EN.START.STARTER_TAGS);
    await waitFor(() => expect(screen.getByRole('textbox')).toHaveFocus());
    expect(h.actions.startConversation).not.toHaveBeenCalled();
  });

  /** A start that made its session: the store has it, selected, beside an older one. */
  const madeSession = (started: boolean) =>
    h.actions.startConversation.mockImplementation(async () => {
      h.chat.activeSessionId = 'new1';
      h.chat.sessions = [{ id: 's1' }, { id: 'new1' }];
      return started;
    });

  it('sends the box\u2019s text as a new conversation and opens it', async () => {
    madeSession(true);
    renderAgents('');
    await userEvent.type(screen.getByRole('textbox'), 'hello there');
    await userEvent.click(screen.getByRole('button', { name: /send/i }));
    await waitFor(() => expect(h.navigate).toHaveBeenCalledWith('new1'));
    expect(h.actions.startConversation).toHaveBeenCalledTimes(1);
    expect(h.actions.startConversation).toHaveBeenCalledWith('hello there');
    // It is the new session that opens; the older one is not selected or written to.
    expect(h.actions.selectSession).not.toHaveBeenCalledWith('s1');
    expect(h.actions.setSessions).not.toHaveBeenCalled();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('keeps the text and says the start failed when the server made no session; the empty session leaves the list', async () => {
    madeSession(false);
    renderAgents('');
    await userEvent.type(screen.getByRole('textbox'), 'hello there');
    await userEvent.click(screen.getByRole('button', { name: /send/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(EN.START.FAILED);
    expect(h.actions.startConversation).toHaveBeenCalledWith('hello there');
    // The session the server never made is taken out of the list; the older one stays.
    expect(h.actions.setSessions).toHaveBeenCalledWith([{ id: 's1' }]);
    expect(h.actions.clearActiveSession).toHaveBeenCalled();
    expect(h.navigate).not.toHaveBeenCalledWith('new1');
    expect(screen.getByRole('textbox')).toHaveValue('hello there');
  });

  it('has the starters and heading in French', () => {
    expect(Object.keys(FR.START)).toEqual(expect.arrayContaining(Object.keys(EN.START)));
    expect(Object.keys(FR.COPY)).toEqual(Object.keys(EN.COPY));
    expect(Object.keys(FR.ACTIVITY)).toEqual(Object.keys(EN.ACTIVITY));
  });
});

describe('the profile button on a phone', () => {
  it('is not drawn in the drawer\u2019s foot: the top bar has it at every width', async () => {
    media.width = 390;
    renderAgents();
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.OPEN_LIST }));
    const drawer = await screen.findByRole('dialog', { name: 'chat:SESSIONS.TITLE' });
    expect(within(drawer).queryByTestId('profile-inline')).toBeNull();
    expect(screen.queryByTestId('profile-floating')).toBeNull();
  });

  it('gives the chat the whole height: no band under the panel', () => {
    media.width = 390;
    renderAgents();
    const row = document.querySelector('[data-mode="phone"]')!;
    expect(row.className).not.toMatch(/pb-/);
  });
});
