/**
 * Folders and the life of a conversation: starting one inside a folder (the chip on the start
 * screen), opening one unfolds its folder once, deleting one takes its id out of its folder, and
 * the cleanup of ids the loaded list does not know. The chat store is a small stand-in whose
 * `startConversation` behaves as the real one (see agentsStart.test.tsx).
 */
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
    pending: null as { sessionId: string; text: string } | null,
    loaded: false,
    create: null as null | ((ok: boolean) => void),
    creates: 0,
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
    deleteSession: vi.fn((id: string) => {
      state.sessions = state.sessions.filter((s) => s.id !== id);
      state.bump();
    }),
    renameSession: vi.fn(),
    clearActiveSession: vi.fn(() => {
      state.activeId = null;
      state.pending = null;
      state.bump();
    }),
    setSessions: vi.fn((sessions: Session[]) => {
      state.sessions = sessions;
      state.bump();
    }),
    takePendingPrompt: vi.fn((id: string) => {
      const text = state.pending?.sessionId === id ? state.pending.text : null;
      if (text !== null) state.pending = null;
      return text;
    }),
    startConversation: vi.fn(async (text: string) => {
      state.creates += 1;
      const id = `new${state.creates}`;
      state.sessions = [{ id, title: '', updatedAt: Date.now() }, ...state.sessions];
      state.activeId = id;
      state.pending = { sessionId: id, text };
      state.bump();
      const ok = await new Promise<boolean>((resolve) => (state.create = resolve));
      if (!ok && state.pending?.sessionId === id) state.pending = null;
      state.bump();
      return ok;
    }),
  };
  return {
    state,
    actions,
    store: new Map<string, unknown>(),
    puts: [] as [string, unknown][],
    failFoldersWrite: false,
    navigate: null as null | ((next: string) => void),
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
    pendingPrompt: h.state.pending,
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
        if (k === 'folders' && h.failFoldersWrite) {
          throw new actual.ApiError({ status: 500, error: { code: 'X', message: 'x' } } as never);
        }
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

const nav = () => screen.getByRole('navigation', { name: 'chat:SESSIONS.TITLE' });
const rowEl = (id: string) => document.querySelector<HTMLElement>(`[data-session-row="${id}"]`);
const headerEl = (id: string) => document.querySelector<HTMLElement>(`[data-nav="f:${id}"]`);
const box = () => screen.getByRole('textbox');
const SEND = { name: /send/i };
const created = (ok: boolean) => act(async () => h.state.create?.(ok));
const startInFolder = async (name: string) => {
  await userEvent.click(within(nav()).getByRole('button', { name: `Actions for folder ${name}` }));
  await userEvent.click(
    await screen.findByRole('menuitem', { name: EN.SESSIONS.FOLDER_NEW_CONVERSATION })
  );
};

beforeEach(() => {
  localStorage.clear();
  registerSpaceStrings('agents', { en: EN, fr: readLocale('fr') });
  Object.assign(h.state, {
    sessions: [
      { id: 'a', title: 'Alpha', updatedAt: day(0) },
      { id: 'b', title: 'Beta', updatedAt: day(-1) },
    ],
    activeId: null,
    pending: null,
    loaded: false,
    create: null,
    creates: 0,
  });
  Object.values(h.actions).forEach((fn) => fn.mockClear());
  h.store = new Map();
  h.puts = [];
  h.failFoldersWrite = false;
});

describe('start a conversation in a folder', () => {
  it('shows the chip, files the new conversation after the first send, and the plain New starts in no folder', async () => {
    seed([f('f-1', 'Launch')]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    await startInFolder('Launch');
    expect(await screen.findByText('In folder: Launch')).toBeInTheDocument();
    await userEvent.type(box(), 'Hello');
    await userEvent.click(screen.getByRole('button', SEND));
    // Nothing is filed until the conversation exists on the server.
    expect(h.puts).toEqual([]);
    await created(true);
    await waitFor(() => expect(stored()).toEqual([f('f-1', 'Launch', ['new1'])]));
    expect(screen.queryByText('In folder: Launch')).toBeNull();
    // The list's New button starts in no folder.
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.NEW_CONVERSATION }));
    expect(screen.queryByText(/^In folder:/)).toBeNull();
  });

  it('the chip\u2019s X starts in no folder', async () => {
    seed([f('f-1', 'Launch')]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    await startInFolder('Launch');
    await userEvent.click(await screen.findByRole('button', { name: EN.START.IN_FOLDER_CLEAR }));
    expect(screen.queryByText('In folder: Launch')).toBeNull();
    await userEvent.type(box(), 'Hello');
    await userEvent.click(screen.getByRole('button', SEND));
    await created(true);
    await waitFor(() => expect(h.state.creates).toBe(1));
    expect(h.puts).toEqual([]);
  });

  it('files the new conversation even when the known list is empty, and keeps older ids', async () => {
    h.state.sessions = [];
    seed([f('f-1', 'Launch', ['ghost'])]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    await startInFolder('Launch');
    await userEvent.type(box(), 'Hello');
    await userEvent.click(screen.getByRole('button', SEND));
    await created(true);
    await waitFor(() => expect(stored()).toEqual([f('f-1', 'Launch', ['ghost', 'new1'])]));
  });

  it('a refused add leaves the conversation in the day groups and says so', async () => {
    seed([f('f-1', 'Launch')]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    await startInFolder('Launch');
    await userEvent.type(box(), 'Hello');
    await userEvent.click(screen.getByRole('button', SEND));
    h.failFoldersWrite = true;
    await created(true);
    await waitFor(() => expect(h.state.creates).toBe(1));
    await waitFor(() => expect(rowEl('new1')).not.toBeNull());
    await waitFor(() =>
      expect(screen.getByRole('region', { name: 'Launch' }).contains(rowEl('new1'))).toBe(false)
    );
    expect(stored()).toEqual([f('f-1', 'Launch')]);
  });

  it('a failed create files nothing and keeps the chip for the next try', async () => {
    seed([f('f-1', 'Launch')]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    await startInFolder('Launch');
    await userEvent.type(box(), 'Keep me');
    await userEvent.click(screen.getByRole('button', SEND));
    await created(false);
    expect(await screen.findByRole('alert')).toHaveTextContent(EN.START.FAILED);
    expect(screen.getByText('In folder: Launch')).toBeInTheDocument();
    expect(h.puts).toEqual([]);
  });
});

describe('open, delete and clean up', () => {
  it('opening a conversation in a folded folder unfolds it once; a fold by hand is kept', async () => {
    seed([f('f-1', 'Launch', ['a']), f('f-2', 'Cuts', ['b'])]);
    localStorage.setItem(
      'agents-layout:[null,null]',
      JSON.stringify({ closedFolders: ['f-1', 'f-2'] })
    );
    const navigate = renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    expect(headerEl('f-1')).toHaveAttribute('aria-expanded', 'false');
    expect(rowEl('a')).toBeNull();
    // Open "a" (as the address would): its folder unfolds, the other stays folded.
    act(() => h.actions.selectSession('a'));
    await waitFor(() => expect(headerEl('f-1')).toHaveAttribute('aria-expanded', 'true'));
    expect(headerEl('f-2')).toHaveAttribute('aria-expanded', 'false');
    expect(navigate).not.toHaveBeenCalled();
    // Fold it by hand: it stays folded, and the header is marked as holding the open one.
    await userEvent.click(headerEl('f-1')!);
    await waitFor(() => expect(headerEl('f-1')).toHaveAttribute('aria-expanded', 'false'));
    expect(headerEl('f-1')).toHaveAttribute('data-has-open', 'true');
    // Opening another conversation unfolds that one's folder.
    act(() => h.actions.selectSession('b'));
    await waitFor(() => expect(headerEl('f-2')).toHaveAttribute('aria-expanded', 'true'));
    expect(headerEl('f-1')).toHaveAttribute('aria-expanded', 'false');
    expect(JSON.parse(localStorage.getItem('agents-layout:[null,null]')!).closedFolders).toEqual([
      'f-1',
    ]);
  });

  it('deleting a conversation takes its id out of its folder, and writes nothing for an unfiled one', async () => {
    seed([f('f-1', 'Launch', ['a', 'b'])]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    await userEvent.click(within(nav()).getByRole('button', { name: 'Actions for Alpha' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.DELETE_ACTION }));
    const box1 = await screen.findByRole('dialog');
    await userEvent.click(within(box1).getByRole('button', { name: EN.SESSIONS.DELETE_ACTION }));
    expect(h.actions.deleteSession).toHaveBeenCalledWith('a');
    await waitFor(() => expect(stored()).toEqual([f('f-1', 'Launch', ['b'])]));
    const writes = h.puts.length;
    h.state.sessions = [...h.state.sessions, { id: 'c', title: 'Gamma', updatedAt: day(-2) }];
    act(() => h.state.bump());
    await userEvent.click(await within(nav()).findByRole('button', { name: 'Actions for Gamma' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.DELETE_ACTION }));
    const box2 = await screen.findByRole('dialog');
    await userEvent.click(within(box2).getByRole('button', { name: EN.SESSIONS.DELETE_ACTION }));
    await waitFor(() => expect(h.actions.deleteSession).toHaveBeenCalledWith('c'));
    expect(h.puts.length).toBe(writes);
  });

  it('never drops a filed id because the list is loaded and does not know it (a failed read looks like that)', async () => {
    h.state.sessions = [{ id: 'a', title: 'Alpha', updatedAt: day(0) }];
    h.state.loaded = true;
    seed([f('f-1', 'Launch', ['a', 'b', 'c'])]);
    renderAgents();
    await screen.findByRole('region', { name: 'Launch' });
    act(() => h.state.bump());
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(h.puts).toEqual([]);
    expect(stored()).toEqual([f('f-1', 'Launch', ['a', 'b', 'c'])]);
  });
});
