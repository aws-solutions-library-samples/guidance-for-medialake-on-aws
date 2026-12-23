/**
 * Starting a conversation inside Agents (dev5 finding F1): a user with no conversation, or none
 * chosen, starts one from the rail or by sending a first message, and the message is never lost.
 * The chat store is a small stand-in whose `startConversation` behaves as the real one: it makes
 * and selects the session before its first await, then waits for the server create.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { SpaceContext, type SpaceContextValue } from '../context';
import { registerSpaceStrings } from '../strings';
import type { SpaceManifest } from '../types';

type Session = { id: string; title: string };

const h = vi.hoisted(() => {
  const state = {
    sessions: [] as Session[],
    activeId: null as string | null,
    pending: null as { sessionId: string; text: string } | null,
    /** Messages the thread sent, as [sessionId, text]. */
    sent: [] as [string, string][],
    /** The server create: resolve(true) made it, resolve(false) refused it. */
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
    deleteSession: vi.fn(),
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
      state.sessions = [{ id, title: '' }, ...state.sessions];
      state.activeId = id;
      state.pending = { sessionId: id, text };
      state.bump();
      const ok = await new Promise<boolean>((resolve) => (state.create = resolve));
      if (!ok && state.pending?.sessionId === id) state.pending = null;
      state.bump();
      return ok;
    }),
  };
  return { state, actions };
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
  }),
}));
vi.mock('@/spaces/agents/src/useThreadHistory', () => ({
  useThreadHistory: () => ({ history: [], ready: true }),
}));
vi.mock('@/shared/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/api')>()),
  api: {
    get: vi.fn(async () => {
      throw Object.assign(new Error('not found'), { status: 404 });
    }),
    put: vi.fn(),
    delete: vi.fn(),
    post: vi.fn(),
  },
}));
vi.mock('@/features/chat/hooks/useCanUseAssistant', () => ({ useCanUseAssistant: () => true }));
vi.mock('@/features/chat/hooks/useApplyUiAction', () => ({ useApplyUiAction: () => vi.fn() }));
vi.mock('@/features/chat/runtime/ChatAgentContext', () => ({
  useChatRuntimeStatus: () => ({ ready: true }),
}));
vi.mock('@/features/chat/runtime/ChatRuntimeProvider', () => ({
  ChatRuntimeBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
// The thread: like PendingPromptSender, it sends the parked prompt of the session it shows.
vi.mock('@/features/chat/runtime/AssistantChatView', async () => {
  const { useEffect } = await import('react');
  return {
    AssistantChatView: function View() {
      const id = h.state.activeId;
      useEffect(() => {
        if (id && h.state.pending?.sessionId === id) {
          h.state.sent.push([id, h.state.pending.text]);
          h.state.pending = null;
        }
      });
      return <div data-testid="conversation">{id}</div>;
    },
  };
});

import AgentsSpace from '@/spaces/agents/src/index';
import { drainInFlightWork } from '@/shared/utils/inFlightWork';

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = join(HERE, '../../../../../extensions/spaces/agents/1.0.0');
const readLocale = (lang: string) =>
  JSON.parse(readFileSync(join(SOURCE, 'locales', `${lang}.json`), 'utf8'));
const EN = readLocale('en');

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

// The start screen's one text box is the chat's own composer box (its name comes from the chat).
const box = () => screen.getByRole('textbox');
const SEND = { name: /send/i };
const newButton = () => screen.getByRole('button', { name: EN.SESSIONS.NEW_CONVERSATION });
const type = async (text: string) => {
  await userEvent.type(box(), text);
  await userEvent.click(screen.getByRole('button', SEND));
};
const created = (ok: boolean) => act(async () => h.state.create?.(ok));

beforeEach(() => {
  registerSpaceStrings('agents', { en: EN, fr: readLocale('fr') });
  Object.assign(h.state, {
    sessions: [],
    activeId: null,
    pending: null,
    sent: [],
    create: null,
    creates: 0,
  });
  Object.values(h.actions).forEach((fn) => fn.mockClear());
});

describe('starting a conversation in Agents', () => {
  it('no conversations at all: the first message starts one and is sent into it', async () => {
    const navigate = renderAgents();
    expect(screen.queryByTestId('conversation')).not.toBeInTheDocument();
    await type('Show me the assets whose names start with qa-seed.');
    // The thread waits for the server create, so nothing is sent yet.
    expect(h.state.sent).toEqual([]);
    expect(screen.queryByTestId('conversation')).not.toBeInTheDocument();
    h.actions.closeChat.mockClear(); // Agents also closes it on mount
    await created(true);
    expect(navigate).toHaveBeenCalledWith('new1');
    await waitFor(() =>
      expect(h.state.sent).toEqual([['new1', 'Show me the assets whose names start with qa-seed.']])
    );
    expect(screen.getByTestId('conversation')).toHaveTextContent('new1');
    expect(h.actions.closeChat).toHaveBeenCalled(); // the side panel stays shut in Agents
  });

  it('some conversations and none chosen: the rail lists them and the box starts a new one', async () => {
    h.state.sessions = [{ id: 's1', title: 'Festival coverage' }];
    renderAgents();
    expect(screen.getByRole('button', { name: /^Festival coverage/ })).toBeInTheDocument();
    await type('Hello');
    await created(true);
    await waitFor(() => expect(h.state.sent).toEqual([['new1', 'Hello']]));
    expect(h.actions.startConversation).toHaveBeenCalledTimes(1);
  });

  it('the create is refused (no scope, or it fails): the message stays in the box, no ghost row', async () => {
    renderAgents();
    await type('Keep me');
    await created(false);
    expect(await screen.findByRole('alert')).toHaveTextContent(EN.START.FAILED);
    expect(box()).toHaveValue('Keep me');
    expect(h.state.sessions).toEqual([]);
    expect(h.state.activeId).toBeNull();
    expect(h.state.sent).toEqual([]);
    // Sending again starts a fresh attempt with the same text.
    await userEvent.click(screen.getByRole('button', SEND));
    await created(true);
    await waitFor(() => expect(h.state.sent).toEqual([['new2', 'Keep me']]));
  });

  it('"New conversation" from an open conversation leads to the box; a second click does nothing more', async () => {
    h.state.sessions = [{ id: 's1', title: 'Festival coverage' }];
    h.state.activeId = 's1';
    const navigate = renderAgents('s1');
    expect(screen.getByTestId('conversation')).toBeInTheDocument();
    await userEvent.dblClick(newButton());
    expect(h.actions.clearActiveSession).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith('');
    expect(box()).toBeInTheDocument();
    expect(h.actions.startConversation).not.toHaveBeenCalled(); // no empty session is made
  });

  it('a double send while the create runs starts one conversation', async () => {
    renderAgents();
    await userEvent.type(box(), 'Once');
    // Two Enter presses in one tick, before React renders the busy box.
    act(() => {
      fireEvent.keyDown(box(), { key: 'Enter' });
      fireEvent.keyDown(box(), { key: 'Enter' });
    });
    await userEvent.click(screen.getByRole('button', SEND));
    expect(h.actions.startConversation).toHaveBeenCalledTimes(1);
    await created(true);
    await waitFor(() => expect(h.state.sent).toEqual([['new1', 'Once']]));
  });

  it('a tenant switch while the create runs: the switch waits for it, and Agents does not open it after', async () => {
    const navigate = renderAgents();
    await type('Under tenant A');
    let drained = false;
    const drain = drainInFlightWork().then(() => (drained = true));
    await act(async () => {});
    expect(drained).toBe(false); // the create is tenant-bound work: the switch waits for it
    // The switch then clears the active session (useTenantSwitch, step 3).
    await act(async () => h.actions.clearActiveSession());
    await created(true);
    await drain;
    expect(drained).toBe(true);
    expect(navigate).not.toHaveBeenCalledWith('new1');
    expect(h.state.sent).toEqual([]);
  });

  it('a session id in the address still selects it (unchanged)', () => {
    h.state.sessions = [{ id: 's1', title: 'Festival coverage' }];
    renderAgents('s1');
    expect(h.actions.selectSession).toHaveBeenCalledWith('s1');
    expect(screen.getByTestId('conversation')).toHaveTextContent('s1');
  });

  it('opened on the bare address with an old conversation kept in the store: the box shows, not the old chat', async () => {
    // dev5, 04:45Z: leave a chat, open Agents from its tile (no id in the address), type: the
    // message went into the old chat (2 -> 4 messages) and no session was made.
    h.state.sessions = [{ id: 'old', title: 'Say one word.' }];
    h.state.activeId = 'old';
    renderAgents('');
    expect(h.actions.clearActiveSession).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('conversation')).not.toBeInTheDocument();
    await type('Hello');
    await created(true);
    // (An earlier test's unsent text may sit in the box; only the id matters here.)
    await waitFor(() => expect(h.state.sent.map(([id]) => id)).toEqual(['new1']));
  });

  it('deleting the open conversation leads to the box, not to the next conversation', async () => {
    h.state.sessions = [
      { id: 'a', title: 'Alpha' },
      { id: 'b', title: 'Bravo' },
    ];
    // As the real store does: the neighbour becomes the active session.
    h.actions.deleteSession.mockImplementation((id: string) => {
      h.state.sessions = h.state.sessions.filter((s) => s.id !== id);
      h.state.activeId = h.state.sessions[0]?.id ?? null;
      h.state.bump();
    });
    renderAgents('b');
    await waitFor(() => expect(h.state.activeId).toBe('b'));
    await userEvent.click(screen.getByRole('button', { name: 'Actions for Bravo' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: EN.SESSIONS.DELETE_ACTION }));
    await userEvent.click(await screen.findByRole('button', { name: EN.SESSIONS.DELETE_ACTION }));
    expect(h.state.activeId).toBeNull();
    expect(screen.queryByTestId('conversation')).not.toBeInTheDocument();
    h.actions.deleteSession.mockReset();
  });

  it('opened on the bare address while a first message waits to go: that conversation is kept', () => {
    h.state.sessions = [{ id: 'new1', title: '' }];
    h.state.activeId = 'new1';
    h.state.pending = { sessionId: 'new1', text: 'Waiting' };
    renderAgents('');
    expect(h.actions.clearActiveSession).not.toHaveBeenCalled();
  });
});
