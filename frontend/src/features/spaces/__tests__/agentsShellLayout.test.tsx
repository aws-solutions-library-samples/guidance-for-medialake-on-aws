/**
 * The Agents shell: three panels, the rail, the drawer, the results panel and its sheet, the
 * title bar, the shortcuts. The chat view, the API and the chat store are mocked; the layout, the
 * tab rules, the preference hooks and the shortcut registry are real.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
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
  sessions: [
    { id: 's1', title: 'Festival coverage', updatedAt: 0 },
    { id: 's2', title: 'Election night', updatedAt: 0 },
  ] as { id: string; title: string; updatedAt: number }[],
  activeId: 's1' as string | null,
  threads: {} as Record<string, unknown[]>,
  actions: {
    loadSessions: vi.fn(),
    selectSession: vi.fn(),
    closeChat: vi.fn(),
    deleteSession: vi.fn(),
    renameSession: vi.fn(),
    clearActiveSession: vi.fn(),
  },
  store: new Map<string, unknown>(),
  puts: [] as [string, unknown][],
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
  canUse: { value: true },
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
vi.mock('@/features/chat/hooks/useCanUseAssistant', () => ({
  useCanUseAssistant: () => h.canUse.value,
}));
vi.mock('@/features/chat/hooks/useApplyUiAction', () => ({ useApplyUiAction: () => vi.fn() }));
vi.mock('@/features/chat/runtime/ChatAgentContext', () => ({
  useChatRuntimeStatus: () => ({ ready: true }),
}));
vi.mock('@/features/chat/runtime/ChatRuntimeProvider', () => ({
  ChatRuntimeBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/features/chat/runtime/AssistantChatView', () => ({
  AssistantChatView: () => (
    <div data-testid="conversation">
      <textarea aria-label="composer" />
    </div>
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
// The profile button needs the whole app (sign-in, tenants); a stand-in shows where it is drawn.
vi.mock('@/features/spaces/components/ProfileButton', () => ({
  ProfileButton: ({ inline }: { inline?: boolean }) => (
    <div data-testid={inline ? 'profile-inline' : 'profile-floating'} />
  ),
}));
vi.mock('@/spaces/agents/src/ResultCards', () => ({
  ResultCards: () => <div data-testid="result-cards">cards</div>,
}));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { get: h.get, post: h.post, put: h.put, delete: h.del } };
});

import { ApiError } from '@/shared/api';
import { __resetShortcutsForTest, registeredShortcuts } from '@/hooks/useGlobalShortcuts';
import AgentsSpace, { fullHeight } from '@/spaces/agents/src/index';
import { layoutStorageKey } from '@/spaces/agents/src/layoutPrefs';

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = join(HERE, '../../../../../extensions/spaces/agents/1.0.0');
const readLocale = (lang: string) =>
  JSON.parse(readFileSync(join(SOURCE, 'locales', `${lang}.json`), 'utf8'));
const EN = readLocale('en');
const PREF = /^me\/spaces\/agents\/prefs\/(.+)$/;
const notFound = () =>
  new ApiError({ status: 404, error: { code: 'NOT_FOUND', message: 'x' } } as never);

let client: QueryClient;
const withTabs = () => {
  h.threads.s1 = [
    { id: 'u1', role: 'user', calls: [] },
    {
      id: 'm1',
      role: 'assistant',
      calls: [{ id: 'c1', name: 'search_assets', args: { q: 'harbour' } }],
    },
  ];
};

function renderAgents() {
  const manifest = JSON.parse(
    readFileSync(join(SOURCE, 'space-manifest.json'), 'utf8')
  ) as SpaceManifest;
  const value: SpaceContextValue = {
    id: 'agents',
    manifest,
    subpath: h.activeId ?? '',
    navigate: h.navigate,
    missingScopes: [],
  };
  return render(
    <QueryClientProvider client={client}>
      <SpaceContext.Provider value={value}>
        <AgentsSpace />
      </SpaceContext.Provider>
    </QueryClientProvider>
  );
}

const setWidth = (width: number) =>
  act(() => {
    media.width = width;
    media.listeners.forEach((l) => l());
  });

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
  registerSpaceStrings('agents', { en: readLocale('en'), fr: readLocale('fr') });
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  h.activeId = 's1';
  h.canUse.value = true;
  h.threads = {};
  h.store = new Map();
  h.puts = [];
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
    const key = decodeURIComponent(PREF.exec(path)![1]);
    h.puts.push([key, structuredClone(body.value)]);
    h.store.set(key, structuredClone(body.value));
    return { data: {} };
  });
  h.post.mockResolvedValue({ data: { items: [] } });
});

afterEach(() => {
  __resetShortcutsForTest();
});

const nav = () => screen.getByRole('navigation', { name: 'chat:SESSIONS.TITLE' });
const resultsPanel = () => screen.queryByRole('complementary', { name: EN.RESULTS.LABEL });
const toggle = () =>
  screen.getByRole('button', {
    name: new RegExp(`^(${EN.PANEL.SHOW_RESULTS}|${EN.PANEL.HIDE_RESULTS})$`),
  });

describe('the Space claims the full-height frame', () => {
  it('exports fullHeight = true (the registry reads it like perPageNotice)', () => {
    expect(fullHeight).toBe(true);
  });
});

describe('three panels in a wide window', () => {
  it('names the sessions list, the conversation and the results as landmarks, and the title as the h1', async () => {
    withTabs();
    renderAgents();
    expect(nav()).toBeInTheDocument();
    const main = screen.getByRole('main', { name: EN.PANEL.CONVERSATION });
    expect(
      within(main).getByRole('heading', { level: 1, name: 'Festival coverage' })
    ).toBeInTheDocument();
    expect(
      await screen.findByRole('complementary', { name: EN.RESULTS.LABEL })
    ).toBeInTheDocument();
    expect(screen.getAllByRole('main')).toHaveLength(1);
  });

  it('shows the status chip of the open session in the title bar', () => {
    renderAgents();
    expect(screen.getByTestId('status-chip')).toHaveTextContent(EN.STATUS.IDLE);
  });

  it('has no results panel while the session has no search or asset tab, and an enabled toggle', async () => {
    renderAgents();
    expect(resultsPanel()).toBeNull();
    expect(toggle()).toBeEnabled();
  });

  it('gives the sessions panel 272 px, the results 480 px (in a 1920 px window)', async () => {
    withTabs();
    const before = window.innerWidth;
    Object.defineProperty(window, 'innerWidth', { value: 1920, configurable: true });
    try {
      renderAgents();
      const aside = await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
      expect(aside).toHaveStyle({ width: '480px' });
      expect(document.querySelector('[data-panel="sessions"]')).toHaveStyle({ width: '272px' });
    } finally {
      Object.defineProperty(window, 'innerWidth', { value: before, configurable: true });
    }
  });

  it('keeps the conversation at 360 px or more: the results panel gives way in a narrow wide window', async () => {
    withTabs();
    const before = window.innerWidth;
    Object.defineProperty(window, 'innerWidth', { value: 1280, configurable: true });
    try {
      renderAgents();
      const aside = await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
      // 1280 - 16 - (272 + 376) = 616 is the room; 480 fits.
      expect(aside).toHaveStyle({ width: '480px' });
      expect(aside.style.maxWidth).toBe('calc(100% - 648px)');
    } finally {
      Object.defineProperty(window, 'innerWidth', { value: before, configurable: true });
    }
  });
});

describe('the results panel opens and closes', () => {
  it('closes with the X, with the title bar toggle and with Esc, and opens with the toggle', async () => {
    withTabs();
    renderAgents();
    await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
    await userEvent.click(screen.getByRole('button', { name: EN.PANEL.CLOSE_RESULTS }));
    expect(resultsPanel()).toBeNull();
    await waitFor(() => expect(toggle()).toHaveFocus());

    await userEvent.click(toggle());
    expect(
      await screen.findByRole('complementary', { name: EN.RESULTS.LABEL })
    ).toBeInTheDocument();
    await userEvent.click(toggle());
    expect(resultsPanel()).toBeNull();

    await userEvent.click(toggle());
    const aside = await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
    await userEvent.click(within(aside).getByRole('button', { name: EN.PANEL.CLOSE_RESULTS }));
    await userEvent.click(toggle());
    await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
    await userEvent.keyboard('{Escape}');
    // Esc outside the panel does nothing: it stays for the composer's own Esc.
    expect(resultsPanel()).not.toBeNull();
    const again = screen.getByRole('complementary', { name: EN.RESULTS.LABEL });
    await act(async () => within(again).getAllByRole('tab')[0].focus());
    await userEvent.keyboard('{Escape}');
    await waitFor(() => expect(resultsPanel()).toBeNull());
  });

  it('keeps the closed panel closed for that session in this browser, and writes nothing to the server for it', async () => {
    withTabs();
    const first = renderAgents();
    await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
    await userEvent.click(screen.getByRole('button', { name: EN.PANEL.CLOSE_RESULTS }));
    expect(JSON.parse(localStorage.getItem(layoutStorageKey(undefined, undefined))!)).toMatchObject(
      {
        closedResults: ['s1'],
      }
    );
    first.unmount();
    client.clear();
    renderAgents();
    await waitFor(() => expect(toggle()).toBeEnabled());
    expect(resultsPanel()).toBeNull();
    // The only server writes are the tab item's own, never a per-session layout item.
    expect(h.puts.every(([key]) => key.startsWith('tabs:') || key === 'pins')).toBe(true);
  });

  it('opens again for a session when a new tab appears', async () => {
    withTabs();
    const view = renderAgents();
    await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
    await userEvent.click(screen.getByRole('button', { name: EN.PANEL.CLOSE_RESULTS }));
    h.threads.s1 = [
      ...h.threads.s1,
      {
        id: 'm2',
        role: 'assistant',
        calls: [{ id: 'c2', name: 'search_assets', args: { q: 'mayor' } }],
      },
    ];
    await act(async () => h.bump());
    expect(
      await screen.findByRole('complementary', { name: EN.RESULTS.LABEL })
    ).toBeInTheDocument();
    expect(
      JSON.parse(localStorage.getItem(layoutStorageKey(undefined, undefined))!).closedResults
    ).toEqual([]);
    expect(view.container).toBeTruthy();
  });
});

describe('the sessions panel resizes', () => {
  it('has a keyboard-operable handle: arrows step 16 px, Shift 48, Home and End go to the ends, kept in the browser', async () => {
    renderAgents();
    const handle = screen.getByRole('separator', { name: EN.SESSIONS.RESIZE });
    expect(handle).toHaveAttribute('aria-valuenow', '272');
    expect(handle).toHaveAttribute('aria-valuemin', '232');
    expect(handle).toHaveAttribute('aria-valuemax', '360');
    handle.focus();
    await userEvent.keyboard('{ArrowRight}');
    expect(handle).toHaveAttribute('aria-valuenow', '288');
    await userEvent.keyboard('{Shift>}{ArrowLeft}{/Shift}');
    expect(handle).toHaveAttribute('aria-valuenow', '240');
    await userEvent.keyboard('{End}');
    expect(handle).toHaveAttribute('aria-valuenow', '360');
    await userEvent.keyboard('{Home}');
    expect(handle).toHaveAttribute('aria-valuenow', '232');
    expect(document.querySelector('[data-panel="sessions"]')).toHaveStyle({ width: '232px' });
    expect(JSON.parse(localStorage.getItem(layoutStorageKey(undefined, undefined))!)).toMatchObject(
      {
        sessionsWidth: 232,
      }
    );
  });

  it('puts the width back to 272 on a double click', async () => {
    renderAgents();
    const handle = screen.getByRole('separator', { name: EN.SESSIONS.RESIZE });
    handle.focus();
    await userEvent.keyboard('{End}');
    await userEvent.dblClick(handle);
    expect(handle).toHaveAttribute('aria-valuenow', '272');
  });

  it('collapses to a 56 px rail and expands again, and keeps that for this user and tenant', async () => {
    const first = renderAgents();
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.COLLAPSE }));
    expect(document.querySelector('[data-panel="sessions"]')).toHaveStyle({ width: '56px' });
    expect(screen.queryByRole('separator', { name: EN.SESSIONS.RESIZE })).toBeNull();
    first.unmount();
    renderAgents();
    expect(document.querySelector('[data-panel="sessions"]')).toHaveStyle({ width: '56px' });
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.EXPAND }));
    expect(document.querySelector('[data-panel="sessions"]')).toHaveStyle({ width: '272px' });
  });

  it('reads another tenant\u2019s layout from its own key', () => {
    localStorage.setItem(
      layoutStorageKey(undefined, 'other'),
      JSON.stringify({ sessionsWidth: 340, rail: true })
    );
    renderAgents();
    expect(document.querySelector('[data-panel="sessions"]')).toHaveStyle({ width: '272px' });
  });
});

describe('a window from 768 to 1279 px', () => {
  beforeEach(() => {
    media.width = 1024;
    withTabs();
  });

  it('shows the sessions as a rail of tiles with a name each, and no results panel beside the chat', async () => {
    renderAgents();
    expect(document.querySelector('[data-panel="sessions"]')).toHaveStyle({ width: '56px' });
    expect(within(nav()).getByRole('button', { name: 'Festival coverage' })).toHaveAttribute(
      'aria-current',
      'page'
    );
    expect(within(nav()).getByRole('button', { name: 'Election night' })).toBeInTheDocument();
    expect(screen.queryByRole('complementary')).toBeNull();
    await waitFor(() => expect(toggle()).toBeEnabled());
  });

  it('opens the results as a sheet only when asked, marks the toggle when a tab arrives, and returns focus to the toggle', async () => {
    renderAgents();
    await waitFor(() => expect(toggle()).toBeEnabled());
    expect(screen.queryByRole('dialog')).toBeNull();
    await userEvent.click(toggle());
    const sheet = await screen.findByRole('dialog', { name: EN.RESULTS.LABEL });
    expect(within(sheet).getByRole('heading', { name: EN.RESULTS.LABEL })).toBeInTheDocument();
    await userEvent.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(toggle()).toHaveFocus());
  });

  it('does not open the sheet by itself when a tab arrives: it marks the toggle', async () => {
    h.threads = {};
    renderAgents();
    expect(toggle()).toBeEnabled();
    // The stored tab item is read first: the baseline is what the first read finds.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    withTabs();
    await act(async () => h.bump());
    await waitFor(() => expect(toggle()).toBeEnabled());
    expect(screen.queryByRole('dialog')).toBeNull();
    await waitFor(() => expect(toggle()).toHaveAttribute('data-new'));
    await userEvent.click(toggle());
    await screen.findByRole('dialog', { name: EN.RESULTS.LABEL });
  });

  it('closes the sheet with its X and returns focus to the toggle', async () => {
    renderAgents();
    await waitFor(() => expect(toggle()).toBeEnabled());
    await userEvent.click(toggle());
    const sheet = await screen.findByRole('dialog', { name: EN.RESULTS.LABEL });
    await userEvent.click(within(sheet).getByRole('button', { name: EN.PANEL.CLOSE_RESULTS }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(toggle()).toHaveFocus());
  });

  it('opens the full list in a drawer from the rail and gives focus back to the rail button on close', async () => {
    renderAgents();
    const expand = within(nav()).getByRole('button', { name: EN.SESSIONS.EXPAND });
    await userEvent.click(expand);
    const drawer = await screen.findByRole('dialog', { name: 'chat:SESSIONS.TITLE' });
    expect(within(drawer).getByRole('searchbox')).toBeInTheDocument();
    await userEvent.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(expand).toHaveFocus());
  });

  it('turns back into three panels at 1280 px', async () => {
    renderAgents();
    await setWidth(1440);
    expect(document.querySelector('[data-panel="sessions"]')).toHaveStyle({ width: '272px' });
    await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
  });
});

describe('a phone', () => {
  beforeEach(() => {
    media.width = 390;
    withTabs();
  });

  it('has a burger that opens the sessions drawer, and returns focus to it when the drawer closes', async () => {
    renderAgents();
    expect(document.querySelector('[data-panel="sessions"]')).toBeNull();
    const burger = screen.getByRole('button', { name: EN.SESSIONS.OPEN_LIST });
    await userEvent.click(burger);
    const drawer = await screen.findByRole('dialog', { name: 'chat:SESSIONS.TITLE' });
    expect(within(drawer).getByRole('button', { name: /^Election night/ })).toBeInTheDocument();
    await userEvent.click(within(drawer).getByRole('button', { name: EN.SESSIONS.CLOSE_LIST }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(burger).toHaveFocus());
  });

  it('opening a session from the drawer closes it and goes to that session', async () => {
    renderAgents();
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.OPEN_LIST }));
    const drawer = await screen.findByRole('dialog', { name: 'chat:SESSIONS.TITLE' });
    await userEvent.click(within(drawer).getByRole('button', { name: /^Election night/ }));
    expect(h.navigate).toHaveBeenCalledWith('s2');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('shows the results full screen with an arrow back, and goes back to the toggle', async () => {
    renderAgents();
    await waitFor(() => expect(toggle()).toBeEnabled());
    await userEvent.click(toggle());
    const sheet = await screen.findByRole('dialog', { name: EN.RESULTS.LABEL });
    await userEvent.click(within(sheet).getByRole('button', { name: EN.PANEL.BACK }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(toggle()).toHaveFocus());
  });
});

describe('defects the break-it pass found', () => {
  it('a drawer closed by a resize does not come back when the window returns to that size', async () => {
    media.width = 390;
    renderAgents();
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.OPEN_LIST }));
    await screen.findByRole('dialog', { name: 'chat:SESSIONS.TITLE' });
    await setWidth(1440);
    await setWidth(390);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('a results sheet closed by a resize does not come back either', async () => {
    media.width = 1024;
    withTabs();
    renderAgents();
    await waitFor(() => expect(toggle()).toBeEnabled());
    await userEvent.click(toggle());
    await screen.findByRole('dialog', { name: EN.RESULTS.LABEL });
    await setWidth(1440);
    await setWidth(1024);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('"/" brings the list back from the rail in a wide window and focuses its search', async () => {
    renderAgents();
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.COLLAPSE }));
    expect(screen.queryByRole('searchbox')).toBeNull();
    await userEvent.click(document.body);
    await userEvent.keyboard('/');
    await waitFor(() => expect(screen.getByRole('searchbox')).toHaveFocus());
  });

  it('"/" with the drawer already open focuses the drawer\u2019s search', async () => {
    media.width = 390;
    renderAgents();
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.OPEN_LIST }));
    const drawer = await screen.findByRole('dialog', { name: 'chat:SESSIONS.TITLE' });
    within(drawer)
      .getByRole('button', { name: /^Election night/ })
      .focus();
    await userEvent.keyboard('/');
    expect(within(drawer).getByRole('searchbox')).toHaveFocus();
  });

  it('the results handle never reports a width the panel cannot have', async () => {
    withTabs();
    const before = window.innerWidth;
    Object.defineProperty(window, 'innerWidth', { value: 1280, configurable: true });
    try {
      localStorage.setItem(
        layoutStorageKey(undefined, undefined),
        JSON.stringify({ sessionsWidth: 360 })
      );
      renderAgents();
      const handle = await screen.findByRole('separator', { name: EN.PANEL.RESIZE_RESULTS });
      handle.focus();
      await userEvent.keyboard('{End}');
      // 1280 - 16 padding - (360 sessions + 376) = 528
      expect(Number(handle.getAttribute('aria-valuenow'))).toBeLessThanOrEqual(528);
      expect(Number(handle.getAttribute('aria-valuemax'))).toBeLessThanOrEqual(528);
    } finally {
      Object.defineProperty(window, 'innerWidth', { value: before, configurable: true });
    }
  });

  it('keeps a main landmark when the assistant is not available', () => {
    h.canUse.value = false;
    renderAgents();
    expect(screen.getByRole('main')).toHaveTextContent(EN.STATUS.UNAVAILABLE);
  });

  it('Ctrl+Shift+O does nothing behind the rename box', async () => {
    renderAgents();
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.MORE }));
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.RENAME }));
    await screen.findByRole('textbox', { name: EN.SESSIONS.RENAME_LABEL });
    fireEvent.keyDown(document.activeElement!, { key: 'O', ctrlKey: true, shiftKey: true });
    expect(h.actions.clearActiveSession).not.toHaveBeenCalled();
  });
});

describe('shortcuts', () => {
  it('leaves Ctrl/Cmd+K and Ctrl/Cmd+I to the app; claims "/", Ctrl/Cmd+Shift+O and Ctrl/Cmd+.', () => {
    renderAgents();
    const chords = registeredShortcuts().map(
      (s) => `${s.mod ? 'mod+' : ''}${s.shift ? 'shift+' : ''}${s.key}`
    );
    expect(chords).toEqual(expect.arrayContaining(['/', 'mod+shift+o', 'mod+.']));
    expect(chords).not.toContain('mod+k');
    expect(chords).not.toContain('mod+i');
  });

  it('"/" focuses the session search when focus is not in a text field, and types a slash when it is', async () => {
    renderAgents();
    const search = screen.getByRole('searchbox');
    await userEvent.click(document.body);
    await userEvent.keyboard('/');
    expect(search).toHaveFocus();
    expect(search).toHaveValue('');
    await userEvent.keyboard('/');
    expect(search).toHaveValue('/');
  });

  it('Ctrl+. toggles the results panel, even from the composer', async () => {
    withTabs();
    renderAgents();
    await screen.findByRole('complementary', { name: EN.RESULTS.LABEL });
    screen.getByLabelText('composer').focus();
    fireEvent.keyDown(document.activeElement!, { key: '.', ctrlKey: true });
    await waitFor(() => expect(resultsPanel()).toBeNull());
    fireEvent.keyDown(document.activeElement!, { key: '.', metaKey: true });
    await waitFor(() => expect(resultsPanel()).not.toBeNull());
  });

  it('Ctrl+Shift+O starts a new conversation', async () => {
    renderAgents();
    fireEvent.keyDown(document.body, { key: 'O', ctrlKey: true, shiftKey: true });
    await waitFor(() => expect(h.actions.clearActiveSession).toHaveBeenCalled());
    expect(h.navigate).toHaveBeenCalledWith('');
  });

  it('does not take a key the focused row has not handled (the palette still sees Ctrl+K)', async () => {
    renderAgents();
    const seen = vi.fn();
    document.addEventListener('keydown', seen);
    try {
      within(nav())
        .getByRole('button', { name: /^Festival coverage/ })
        .focus();
      await userEvent.keyboard('{Control>}k{/Control}');
      expect(seen).toHaveBeenCalled();
    } finally {
      document.removeEventListener('keydown', seen);
    }
  });
});
