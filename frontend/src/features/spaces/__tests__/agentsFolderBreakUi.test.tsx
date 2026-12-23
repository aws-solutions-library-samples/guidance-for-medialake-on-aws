/** Hostile UI tests for Agents folders. The chat store and API are stand-ins (as in agentsFolderStart). */
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { SpaceContext, type SpaceContextValue } from '../context';
import { registerSpaceStrings } from '../strings';
import type { SpaceManifest } from '../types';

type Session = { id: string; title: string; updatedAt?: number };

const h = vi.hoisted(() => {
  const state = {
    sessions: [] as { id: string; title: string; updatedAt?: number }[],
    activeId: null as string | null,
    loaded: true,
    version: 0,
    listeners: new Set<() => void>(),
    bump() {
      state.version += 1;
      state.listeners.forEach((l) => l());
    },
  };
  const actions = {
    loadSessions: vi.fn(),
    selectSession: vi.fn((id: string) => {
      state.activeId = id;
      state.bump();
    }),
    closeChat: vi.fn(),
    deleteSession: vi.fn(),
    renameSession: vi.fn(),
    clearActiveSession: vi.fn(),
    setSessions: vi.fn(),
    takePendingPrompt: vi.fn(() => null),
    startConversation: vi.fn(),
  };
  return {
    state,
    actions,
    store: new Map<string, unknown>(),
    puts: [] as [string, unknown][],
  };
});

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/features/chat/store', async () => {
  const { useSyncExternalStore } = await import('react');
  const useTick = () =>
    useSyncExternalStore(
      (l) => (h.state.listeners.add(l), () => h.state.listeners.delete(l)),
      () => h.state.version
    );
  return {
    useChatSessions: () => (useTick(), h.state.sessions),
    useActiveSessionId: () => (useTick(), h.state.activeId),
    useChatActions: () => h.actions,
    useUnreadSessionIds: () => [],
  };
});
vi.mock('@/features/chat/store/chatStore', () => ({
  getChatState: () => ({
    activeSessionId: h.state.activeId,
    sessions: h.state.sessions,
    pendingPrompt: null,
    sessionsLoaded: h.state.loaded,
  }),
}));
vi.mock('@/spaces/agents/src/useThreadHistory', () => ({
  useThreadHistory: () => ({ history: [], ready: true }),
}));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  const notFound = () =>
    new actual.ApiError({ status: 404, error: { code: 'X', message: 'x' } } as never);
  const key = (path: string) => decodeURIComponent(/prefs\/(.+)$/.exec(path)![1]);
  return {
    ...actual,
    api: {
      get: vi.fn(async (path: string) => {
        if (path.startsWith('agents/runs'))
          return { data: { items: [], pagination: { hasMore: false } } };
        const k = key(path);
        if (!h.store.has(k)) throw notFound();
        return { data: { key: k, value: structuredClone(h.store.get(k)) } };
      }),
      put: vi.fn(async (path: string, body: { value: unknown }) => {
        const k = key(path);
        h.puts.push([k, structuredClone(body.value)]);
        h.store.set(k, structuredClone(body.value));
        return { data: {} };
      }),
      delete: vi.fn(async (path: string) => {
        if (!h.store.delete(key(path))) throw notFound();
      }),
      post: vi.fn(),
    },
  };
});
vi.mock('@/features/chat/hooks/useCanUseAssistant', () => ({ useCanUseAssistant: () => true }));
vi.mock('@/features/chat/hooks/useApplyUiAction', () => ({ useApplyUiAction: () => vi.fn() }));
vi.mock('@/features/chat/runtime/ChatAgentContext', () => ({
  useChatRuntimeStatus: () => ({ ready: true }),
}));
vi.mock('@/features/chat/runtime/ChatRuntimeProvider', () => ({
  ChatRuntimeBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/features/chat/runtime/AssistantChatView', () => ({
  AssistantChatView: () => <div data-testid="conversation" />,
}));

import AgentsSpace from '@/spaces/agents/src/index';
import type { Folder } from '@/spaces/agents/src/sessionFolders';

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = join(HERE, '../../../../../extensions/spaces/agents/1.0.0');
const readLocale = (lang: string) =>
  JSON.parse(readFileSync(join(SOURCE, 'locales', `${lang}.json`), 'utf8'));
const EN = readLocale('en');
const f = (id: string, name: string, chats: string[] = []): Folder => ({ id, name, chats });
const seed = (folders: Folder[]) => h.store.set('folders', { folders });
const stored = () => (h.store.get('folders') as { folders: Folder[] } | undefined)?.folders;
const nav = () => screen.getByRole('navigation', { name: 'chat:SESSIONS.TITLE' });
const day = (offset: number) => {
  const d = new Date();
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() + offset, 12).getTime();
};

function renderAgents(subpath = '') {
  const navigate = vi.fn((next: string) => {
    if (next) h.actions.selectSession(next);
  });
  const manifest = JSON.parse(
    readFileSync(join(SOURCE, 'space-manifest.json'), 'utf8')
  ) as SpaceManifest;
  const value: SpaceContextValue = { id: 'agents', manifest, subpath, navigate, missingScopes: [] };
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <SpaceContext.Provider value={value}>
        <AgentsSpace />
      </SpaceContext.Provider>
    </QueryClientProvider>
  );
  return navigate;
}

beforeEach(() => {
  localStorage.clear();
  registerSpaceStrings('agents', { en: EN, fr: readLocale('fr') });
  Object.assign(h.state, {
    sessions: [
      { id: 'a', title: 'Alpha', updatedAt: day(0) },
      { id: 'b', title: 'Beta', updatedAt: day(-1) },
      { id: 'c', title: 'Gamma', updatedAt: day(-2) },
    ] as Session[],
    activeId: null,
    loaded: true,
  });
  Object.values(h.actions).forEach((fn) => fn.mockClear());
  h.store = new Map();
  h.puts = [];
});

describe('names are text', () => {
  it('an <img onerror> folder name is drawn as text and no element is made', async () => {
    seed([f('f-1', '<img src=x onerror=alert(1)>', ['a'])]);
    renderAgents();
    await screen.findByRole('region', { name: '<img src=x onerror=alert(1)>' });
    expect(document.querySelector('img')).toBeNull();
  });
});

describe('the cleanup of ids the list does not know', () => {
  it('never drops a filed conversation when the loaded list holds only some of them (a page, a failed read)', async () => {
    // The list answered with only 'a'. 'b' and 'c' exist on the server (the first read was cut).
    h.state.sessions = [{ id: 'a', title: 'Alpha', updatedAt: day(0) }];
    seed([f('f-1', 'Launch', ['a', 'b', 'c'])]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    await act(async () => undefined);
    // `sessionsLoaded` is also true after a FAILED list read (chatStore catch branch), so the page
    // cannot tell this list from the server's. Ids of conversations that exist must stay filed.
    expect(stored()).toEqual([f('f-1', 'Launch', ['a', 'b', 'c'])]);
  });
});

describe('Tab stops with drag on (wide window)', () => {
  it('has exactly one Tab stop in the whole list, headers, rows, menus, New folder row included', async () => {
    seed([f('f-1', 'Launch', ['a']), f('f-2', 'Cuts', [])]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    // Drag is on: rows carry the drag marker.
    expect(nav().querySelector('[data-draggable="true"]')).not.toBeNull();
    const stops = [
      ...nav().querySelectorAll<HTMLElement>('[data-nav], [data-session-menu], [data-folder-menu]'),
    ]
      .filter((el) => el.tabIndex >= 0)
      .map(
        (el) =>
          el.getAttribute('data-nav') ??
          el.getAttribute('data-session-menu') ??
          el.getAttribute('data-folder-menu')
      );
    expect(stops).toHaveLength(1);
    // And nothing else inside the scrollable list is focusable by Tab.
    const list = nav().querySelector('.overflow-y-auto') as HTMLElement;
    const extra = [...list.querySelectorAll<HTMLElement>('*')].filter(
      (el) => el.tabIndex >= 0 && !el.matches('[data-nav]')
    );
    expect(extra.map((e) => e.outerHTML.slice(0, 80))).toEqual([]);
  });
});

describe('a folder deleted while the start screen chip shows it', () => {
  it('drops the chip and the next conversation is filed nowhere', async () => {
    seed([f('f-1', 'Launch', ['a'])]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    await userEvent.click(within(nav()).getByRole('button', { name: 'Actions for folder Launch' }));
    await userEvent.click(
      await screen.findByRole('menuitem', { name: EN.SESSIONS.FOLDER_NEW_CONVERSATION })
    );
    expect(await screen.findByText('In folder: Launch')).toBeInTheDocument();
    // Delete it with F2-style key path: focus header, press Delete, confirm.
    const header = document.querySelector<HTMLElement>('[data-nav="f:f-1"]')!;
    header.focus();
    await userEvent.keyboard('{Delete}');
    await userEvent.click(await screen.findByRole('button', { name: EN.SESSIONS.FOLDER_DELETE }));
    await waitFor(() => expect(stored()).toEqual([]));
    expect(screen.queryByText('In folder: Launch')).toBeNull();
  });
});

describe('keys on the Start over button and the New folder row', () => {
  it('F2 and Delete on the New folder row do nothing; Right does not move focus away', async () => {
    seed([f('f-1', 'Launch', ['a'])]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    const row = document.querySelector<HTMLElement>('[data-nav="new"]')!;
    row.focus();
    await userEvent.keyboard('{F2}{Delete}{ArrowRight}{ArrowLeft}');
    expect(document.activeElement).toBe(row);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(h.puts).toEqual([]);
  });

  it('Home and End from the Start over button reach the first and last item; bad data is never overwritten by a key', async () => {
    h.store.set('folders', { folders: 'junk' });
    renderAgents();
    const start = await screen.findByRole('button', { name: EN.SESSIONS.START_OVER });
    start.focus();
    await userEvent.keyboard('{F2}{Delete}{End}');
    expect(document.activeElement?.getAttribute('data-nav')).toBe('s:c');
    await userEvent.keyboard('{Home}');
    expect(document.activeElement).toBe(start);
    expect(h.store.get('folders')).toEqual({ folders: 'junk' });
    expect(h.puts).toEqual([]);
  });
});
