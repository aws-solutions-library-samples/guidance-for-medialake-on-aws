/**
 * A launcher tile press starts a new conversation in the Space it opens (O1 to O6 of the
 * launcher-new-session work). The REAL chat store, the REAL sessions client and the REAL panel
 * effect run over a small fake server; only the runtime and the slide panel are stood in.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { StrictMode, type ReactNode } from 'react';
import { act, cleanup, render, renderHook } from '@testing-library/react';

interface ServerRow {
  sessionId: string;
  title: string;
  createdAt: string;
  updatedAt: string;
  messageCount: number;
  agentId: string;
}
/** The fake server: its sessions, and every create it was asked for. */
const server = vi.hoisted(() => ({
  rows: [] as ServerRow[],
  creates: [] as string[],
  /** Holds the list answer until released, to press while the list is still loading. */
  hold: null as null | Promise<void>,
  holdMessages: false,
  /** The list read fails. */
  failList: false,
  /** How long a create takes, in ms. */
  postDelay: 0,
  /** How long each list answer takes, by call number since the last seed, in ms. */
  listDelays: [] as number[],
  listCalls: 0,
  /** The titles the creates carried, by session id. */
  titles: {} as Record<string, string>,
  /** The sessions a run was started in. */
  runs: [] as string[],
  /** The next creates to fail, as a count. */
  failCreates: 0,
  /** Every call, as "METHOD url", so a test can say what the server was NOT asked. */
  calls: [] as string[],
}));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  const get = async (url: string) => {
    server.calls.push(`GET ${url}`);
    if (url === 'agents') return { data: { items: [{ id: 'agent-1', systemManaged: true }] } };
    if (url.startsWith('agents/sessions/')) {
      // A transcript still being written is not on the server yet: the answer never comes.
      if (server.holdMessages) return new Promise(() => {});
      return { data: { items: [], pagination: { hasMore: false } } };
    }
    if (url.startsWith('agents/sessions')) {
      if (server.hold) await server.hold;
      if (server.failList) throw new Error('list failed');
      // The answer is what the server held when asked, however late it arrives.
      const snapshot = server.rows.map((r) => ({ ...r }));
      const delay = server.listDelays[server.listCalls++];
      if (delay) await new Promise((r) => setTimeout(r, delay));
      return { data: snapshot };
    }
    throw new Error(`unexpected GET ${url}`);
  };
  const post = async (url: string, body: { sessionId: string; title: string }) => {
    server.calls.push(`POST ${url}`);
    if (url === 'agents/runs') {
      server.runs.push(body.sessionId);
      return { data: { runId: `run-${server.runs.length}`, status: 'running' } };
    }
    if (url !== 'agents/sessions') throw new Error(`unexpected POST ${url}`);
    server.creates.push(body.sessionId);
    server.titles[body.sessionId] = body.title;
    if (server.failCreates > 0) {
      server.failCreates -= 1;
      throw Object.assign(new Error('create failed'), { status: 500 });
    }
    if (server.postDelay) await new Promise((r) => setTimeout(r, server.postDelay));
    const now = new Date().toISOString();
    const row = {
      sessionId: body.sessionId,
      title: body.title,
      createdAt: now,
      updatedAt: now,
      // The server keeps 0 here whatever the session holds (reviewer F7).
      messageCount: 0,
      agentId: 'agent-1',
    };
    server.rows.push(row);
    return { data: row };
  };
  return {
    ...actual,
    api: {
      ...actual.api,
      get,
      post,
      put: async (url: string) => {
        server.calls.push(`PUT ${url}`);
        return {};
      },
      patch: async (url: string) => {
        server.calls.push(`PATCH ${url}`);
        return {};
      },
      delete: async (url: string) => {
        server.calls.push(`DELETE ${url}`);
        return {};
      },
    },
  };
});
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (k: string) => k }),
  i18n: { t: (k: string) => k },
}));
vi.mock('@/i18n/i18n', () => ({ default: { language: 'en' } }));
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => vi.fn() }));
vi.mock('@/shared/components/SlidePanel', () => ({
  SlidePanel: ({ children, isOpen }: { children: ReactNode; isOpen: boolean }) =>
    isOpen ? <aside>{children}</aside> : null,
}));
vi.mock('../../hooks/useApplyUiAction', () => ({ useApplyUiAction: () => () => undefined }));
vi.mock('../../runtime/ChatAgentContext', () => ({
  useChatAgentId: () => 'agent-1',
  useChatRuntimeStatus: () => ({ ready: true, configured: true }),
}));
vi.mock('../../runtime/PendingPromptSender', () => ({ PendingPromptSender: () => null }));
vi.mock('../../runtime/ChatRuntimeProvider', () => ({
  ChatRuntimeBoundary: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock('../../runtime/AssistantChatView', () => ({ AssistantChatView: () => null }));

import { ChatPanel } from '../ChatPanel';
import { createTurnController } from '../../runtime/turnController';
import { getChatState, useChatSessions } from '../../store/chatStore';
import { clearActiveSpaceId, setActiveSpaceId } from '@/shared/api/activeSpace';

const old = (id: string): ServerRow => ({
  sessionId: id,
  title: `Old ${id}`,
  createdAt: '2026-12-01T10:00:00Z',
  updatedAt: id === 'a' ? '2026-12-02T10:00:00Z' : '2026-12-01T12:00:00Z',
  messageCount: 3,
  agentId: 'agent-1',
});

/** Lets the panel's list call, the create and the re-render finish. */
async function settle(steps = 10) {
  for (let i = 0; i < steps; i++) {
    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });
  }
}

const chat = () => getChatState();
/** The conversations kept in the page only (a cast, so the file also runs on code without them). */
const localOnly = () =>
  (chat() as unknown as { localOnly?: Record<string, string> }).localOnly ?? {};
const ids = () => chat().sessions.map((s) => s.id);

/** The server holds `rows`; the store has listed them, the panel is closed, `active` is open. */
async function seed(rows: ServerRow[], active?: string) {
  server.rows = rows.map((r) => ({ ...r }));
  server.creates = [];
  server.titles = {};
  server.runs = [];
  server.failCreates = 0;
  server.calls = [];
  server.hold = null;
  server.holdMessages = false;
  server.failList = false;
  server.postDelay = 0;
  server.listDelays = [];
  chat().actions.closeChat();
  // An earlier test's conversations that were never sent: forget them (no server call).
  for (const id of Object.keys(localOnly())) chat().actions.deleteSession(id);
  chat().actions.clearActiveSession();
  // A new server: the store forgets the conversations earlier tests made, and the empty one
  // an earlier launch made.
  chat().actions.setSessions([]);
  const leftover = chat().launchEmptyId;
  if (leftover) chat().actions.noteSent(leftover);
  await chat().actions.loadSessions();
  if (active) chat().actions.selectSession(active);
  chat().actions.clearLaunch();
  server.listCalls = 0;
  server.calls = [];
}

/**
 * The first send in a conversation, as the app does it: the composer notes the send, then the
 * turn controller starts the run, which needs the session on the server.
 */
async function firstSend(sessionId: string, text = 'hello') {
  chat().actions.noteSent(sessionId);
  return createTurnController({ sessionId }).beginRun({
    threadId: sessionId,
    runId: 'agui-run',
    messages: [{ id: 'm1', role: 'user', content: text }],
    tools: [],
    context: [],
    state: {},
    forwardedProps: {},
  } as never);
}

/** One visit to Library from a tile press: mark, mount the panel, open it. */
async function launchLibrary({ panelOpen }: { panelOpen: boolean }) {
  if (panelOpen) act(() => chat().actions.openChat());
  else act(() => chat().actions.closeChat());
  chat().actions.markLaunch('library');
  const view = render(<ChatPanel />);
  if (!panelOpen) act(() => chat().actions.openChat());
  await settle();
  return view;
}

beforeEach(() => {
  setActiveSpaceId('library');
});
afterEach(() => {
  cleanup();
  clearActiveSpaceId();
});

describe('a launch press, panel open (O1)', () => {
  it('shows a new empty conversation and leaves every older one as it was', async () => {
    await seed([old('a'), old('b')], 'a');
    act(() => chat().actions.addMessage({ role: 'user', content: 'prior text' }));
    const before = chat().sessions.map(({ id, title, messageCount }) => ({
      id,
      title,
      messageCount,
    }));

    await launchLibrary({ panelOpen: true });

    const after = chat();
    expect(after.activeSessionId).not.toBe('a');
    expect(after.activeSessionId).not.toBe('b');
    expect(after.messages).toEqual([]);
    // Exactly one new session, kept in the page and not made on the server yet, with a
    // placeholder title so the first send's words become its title (ChatRunNotifier, unchanged).
    expect(server.creates).toEqual([]);
    // Nothing the server was asked mentions it (no history read, no create).
    expect(server.calls.filter((c) => c.includes(after.activeSessionId as string))).toEqual([]);
    expect(localOnly()[after.activeSessionId as string]).toBeDefined();
    const fresh = after.sessions.find((s) => s.id === after.activeSessionId);
    expect(fresh).toMatchObject({ titleIsPlaceholder: true, messageCount: 0 });
    for (const prior of before) {
      expect(after.sessions.find((s) => s.id === prior.id)).toMatchObject(prior);
    }
    expect(before.map((s) => s.title)).toEqual(['Old a', 'Old b']);
  });
});

describe('a launch press, panel closed (O2)', () => {
  it('makes nothing at the press, and starts new the first time the panel opens', async () => {
    await seed([old('a')], 'a');
    render(<ChatPanel />);
    chat().actions.markLaunch('library');
    await settle();
    expect(ids()).toEqual(['a']);
    expect(server.creates).toEqual([]);
    expect(chat().activeSessionId).toBe('a');

    act(() => chat().actions.openChat());
    await settle();
    expect(chat().activeSessionId).not.toBe('a');
    expect(server.creates).toEqual([]);
  });

  it('a second open in the same visit keeps the new one', async () => {
    await seed([old('a')], 'a');
    await launchLibrary({ panelOpen: false });
    const made = chat().activeSessionId;
    act(() => chat().actions.closeChat());
    act(() => chat().actions.openChat());
    await settle();
    expect(chat().activeSessionId).toBe(made);
    expect(server.creates).toEqual([]);
  });
});

describe('repeated launches with no message sent (O3)', () => {
  it('leave one empty conversation that the next launch reuses', async () => {
    await seed([old('a')], 'a');
    const first = await launchLibrary({ panelOpen: true });
    const made = chat().activeSessionId;
    first.unmount();
    for (let i = 0; i < 3; i++) {
      const view = await launchLibrary({ panelOpen: i % 2 === 0 });
      view.unmount();
    }
    expect(chat().activeSessionId).toBe(made);
    expect(server.creates).toEqual([]);
    expect(ids()).toHaveLength(2);
  });

  it('reuses it after the user looked at another conversation', async () => {
    await seed([old('a')], 'a');
    const first = await launchLibrary({ panelOpen: true });
    const made = chat().activeSessionId;
    act(() => chat().actions.selectSession('a'));
    first.unmount();
    await launchLibrary({ panelOpen: true });
    expect(chat().activeSessionId).toBe(made);
    expect(server.creates).toEqual([]);
  });

  it('starts another one once a message was sent in the empty one', async () => {
    await seed([old('a')], 'a');
    const first = await launchLibrary({ panelOpen: true });
    const made = chat().activeSessionId as string;
    // The first send makes the server row; a run's start then counts the user's message
    // (ChatRunNotifier -> updateSessionMeta).
    await act(async () => {
      await firstSend(made);
    });
    act(() => chat().actions.updateSessionMeta(made, { messageCount: 1 }));
    first.unmount();

    await launchLibrary({ panelOpen: true });
    expect(chat().activeSessionId).not.toBe(made);
    // Only the first send made a row; the second press made none.
    expect(server.creates).toEqual([made]);
    // The list's stale 0 does not wipe what the store learned.
    expect(chat().sessions.find((s) => s.id === made)?.messageCount).toBe(1);
  });

  it('works with no conversation at all', async () => {
    await seed([]);
    await launchLibrary({ panelOpen: true });
    expect(ids()).toHaveLength(1);
    expect(chat().activeSessionId).toBe(ids()[0]);
    expect(server.creates).toEqual([]);
  });

  it('shows the new conversation before the list read ends, and keeps it after', async () => {
    await seed([old('a')], 'a');
    let release = () => {};
    server.hold = new Promise<void>((r) => (release = r));
    act(() => chat().actions.openChat());
    chat().actions.markLaunch('library');
    render(<ChatPanel />);
    await settle();
    // The list read is still held: whatever is typed now goes to the new conversation.
    const made = chat().activeSessionId;
    expect(made).not.toBe('a');
    expect(chat().messages).toEqual([]);
    expect(server.creates).toEqual([]);
    release();
    await settle();
    expect(chat().activeSessionId).toBe(made);
    expect(server.creates).toEqual([]);
  });

  it('a press with the panel closed, opened during a held list read, starts new at once', async () => {
    await seed([old('a')], 'a');
    render(<ChatPanel />);
    chat().actions.markLaunch('library');
    await settle();
    let release = () => {};
    server.hold = new Promise<void>((r) => (release = r));
    act(() => chat().actions.openChat());
    await settle();
    const made = chat().activeSessionId;
    expect(made).not.toBe('a');
    expect(server.creates).toEqual([]);
    release();
    await settle();
    expect(chat().activeSessionId).toBe(made);
  });

  it('a failed list read keeps the new conversation', async () => {
    await seed([old('a')], 'a');
    server.failList = true;
    act(() => chat().actions.openChat());
    chat().actions.markLaunch('library');
    render(<ChatPanel />);
    await settle();
    const made = chat().activeSessionId;
    expect(made).not.toBe('a');
    expect(server.creates).toEqual([]);
  });

  it('two presses during one held read leave one new conversation', async () => {
    await seed([old('a')], 'a');
    let release = () => {};
    server.hold = new Promise<void>((r) => (release = r));
    const first = await launchLibrary({ panelOpen: true });
    const made = chat().activeSessionId;
    first.unmount();
    await launchLibrary({ panelOpen: true });
    expect(chat().activeSessionId).toBe(made);
    release();
    await settle();
    expect(chat().activeSessionId).toBe(made);
    expect(server.creates).toEqual([]);
  });

  it('with no mark, a held list read still ends on the prior conversation', async () => {
    await seed([old('a'), old('b')], 'b');
    let release = () => {};
    server.hold = new Promise<void>((r) => (release = r));
    act(() => chat().actions.openChat());
    render(<ChatPanel />);
    await settle();
    expect(chat().activeSessionId).toBe('b');
    release();
    await settle();
    expect(chat().activeSessionId).toBe('b');
    expect(server.creates).toEqual([]);
  });

  it('a mark for another Space during a held read is not used', async () => {
    await seed([old('a')], 'a');
    let release = () => {};
    server.hold = new Promise<void>((r) => (release = r));
    chat().actions.markLaunch('agents');
    act(() => chat().actions.openChat());
    render(<ChatPanel />);
    await settle();
    expect(chat().activeSessionId).toBe('a');
    release();
    await settle();
    expect(chat().activeSessionId).toBe('a');
    expect(server.creates).toEqual([]);
  });
});

describe('a list answer that comes before the create lands (helper finds 1 and 2)', () => {
  it("keeps the new conversation through React's dev-only second run of the open effect", async () => {
    await seed([old('a'), old('b')], 'a');
    server.postDelay = 150;
    server.listDelays = [10, 50];
    act(() => chat().actions.openChat());
    chat().actions.markLaunch('library');
    render(
      <StrictMode>
        <ChatPanel />
      </StrictMode>
    );
    await settle(30);
    expect(server.creates).toEqual([]);
    const made = chat().activeSessionId as string;
    expect(made).not.toBe('a');
    expect(made).not.toBe('b');
    expect(ids()).toContain(made);
    // Both runs of the effect found the one conversation, not two.
    expect(Object.keys(localOnly())).toEqual([made]);
  });

  it('keeps the new conversation in the list when the list is read again mid-create', async () => {
    await seed([old('a')], 'a');
    server.postDelay = 150;
    await launchLibrary({ panelOpen: true });
    const made = chat().activeSessionId as string;
    // The first send starts the create; the list is read while it is out.
    let sending: Promise<unknown> = Promise.resolve();
    act(() => {
      sending = firstSend(made);
    });
    await act(async () => {
      await chat().actions.loadSessions();
    });
    await act(async () => {
      await sending;
    });
    expect(ids()).toContain(made);
    expect(chat().activeSessionId).toBe(made);
    await settle(20);
  });
});

describe('a late list answer that predates the create (fix 2 helper finds 1 and 2)', () => {
  it('from an earlier mount, after a send, does not move the chat back to an older one', async () => {
    await seed([old('a')], 'a');
    server.postDelay = 400;
    server.listDelays = [900];
    // An earlier panel mount, no mark: its read A lists only `a` and answers at 900 ms.
    act(() => chat().actions.openChat());
    const earlier = render(<ChatPanel />);
    await settle(1);
    earlier.unmount();
    // A tile press, a new panel: conversation N, then a message in it.
    chat().actions.markLaunch('library');
    render(<ChatPanel />);
    await settle(2);
    const made = chat().activeSessionId as string;
    expect(made).not.toBe('a');
    // The first send: its create is out (400 ms) while the earlier read answers late.
    act(() => {
      void firstSend(made);
    });
    await settle(120);
    expect(chat().activeSessionId).toBe(made);
    expect(ids()).toContain(made);
  });

  it('in one mount, after a send, keeps the new conversation in the list', async () => {
    await seed([old('a')], 'a');
    server.postDelay = 400;
    server.listDelays = [800];
    act(() => chat().actions.openChat());
    chat().actions.markLaunch('library');
    render(<ChatPanel />);
    await settle(5);
    const made = chat().activeSessionId as string;
    act(() => {
      void firstSend(made);
    });
    await settle(120);
    expect(chat().activeSessionId).toBe(made);
    expect(ids()).toContain(made);
  });
});

describe('a send before the run has started (helper find 3)', () => {
  it('is not reused as empty by the next launch', async () => {
    await seed([old('a')], 'a');
    const first = await launchLibrary({ panelOpen: true });
    const made = chat().activeSessionId as string;
    // ThreadComposer.send notes the send at once; RUN_STARTED has not counted it yet.
    act(() => chat().actions.noteSent(made));
    first.unmount();
    await launchLibrary({ panelOpen: true });
    expect(chat().activeSessionId).not.toBe(made);
    // Neither conversation was sent through the run path here, so the server made none.
    expect(server.creates).toEqual([]);
  });
});

describe('what is not a launch (O4)', () => {
  it('keeps the conversation when no tile was pressed (reload, deep link, back)', async () => {
    await seed([old('a'), old('b')], 'b');
    act(() => chat().actions.openChat());
    render(<ChatPanel />);
    await settle();
    expect(chat().activeSessionId).toBe('b');
    expect(server.creates).toEqual([]);
  });

  it('keeps the conversation a row or the toast View names, even after a press', async () => {
    await seed([old('a'), old('b')], 'a');
    chat().actions.markLaunch('library');
    // ChatRunNotifier's View: openChat(); selectSession(id).
    act(() => {
      chat().actions.openChat();
      chat().actions.selectSession('b');
    });
    render(<ChatPanel />);
    await settle();
    expect(chat().activeSessionId).toBe('b');
    expect(server.creates).toEqual([]);
  });

  it('keeps the dock conversation and its waiting prompt', async () => {
    await seed([old('a')], 'a');
    chat().actions.markLaunch('library');
    await act(async () => {
      await chat().actions.startConversation('hello there');
    });
    const dockId = chat().activeSessionId;
    render(<ChatPanel />);
    await settle();
    expect(chat().activeSessionId).toBe(dockId);
    expect(chat().pendingPrompt).toEqual({ sessionId: dockId, text: 'hello there' });
    expect(server.creates).toEqual([dockId]);
  });

  it('ignores a mark for another Space (Agents tile, then Library by a link)', async () => {
    await seed([old('a'), old('b')], 'a');
    chat().actions.markLaunch('agents');
    act(() => chat().actions.openChat());
    render(<ChatPanel />);
    await settle();
    expect(chat().activeSessionId).toBe('a');
    expect(server.creates).toEqual([]);
  });
});

describe('the mark does not leak (O5)', () => {
  it('is not kept in the browser store', () => {
    chat().actions.markLaunch('library');
    const saved = localStorage.getItem('medialake-chat') ?? '';
    expect(saved).not.toContain('launch');
    expect(saved).not.toContain('library');
  });
});

describe('a launch conversation stays in the page until the first send (local draft)', () => {
  it('the first send makes exactly one create with the usual title, then the run goes to it', async () => {
    await seed([old('a')], 'a');
    await launchLibrary({ panelOpen: true });
    const made = chat().activeSessionId as string;
    expect(server.creates).toEqual([]);
    await act(async () => {
      await firstSend(made);
    });
    expect(server.creates).toEqual([made]);
    expect(server.titles[made]).toBe('chat:SESSIONS.DEFAULT_TITLE');
    expect(server.runs).toEqual([made]);
    // The create came before the run.
    const order = server.calls.filter(
      (c) => c === 'POST agents/sessions' || c === 'POST agents/runs'
    );
    expect(order).toEqual(['POST agents/sessions', 'POST agents/runs']);
    expect(localOnly()[made]).toBeUndefined();
  });

  it('two sends at once make one create and two runs', async () => {
    await seed([old('a')], 'a');
    server.postDelay = 50;
    await launchLibrary({ panelOpen: true });
    const made = chat().activeSessionId as string;
    await act(async () => {
      await Promise.all([firstSend(made, 'one'), firstSend(made, 'two')]);
    });
    expect(server.creates).toEqual([made]);
    expect(server.runs).toEqual([made, made]);
  });

  it('a create that fails starts no run, keeps it local, and the next send tries again', async () => {
    await seed([old('a')], 'a');
    await launchLibrary({ panelOpen: true });
    const made = chat().activeSessionId as string;
    server.failCreates = 1;
    await act(async () => {
      await expect(firstSend(made)).rejects.toThrow();
    });
    expect(server.runs).toEqual([]);
    expect(localOnly()[made]).toBeDefined();
    expect(ids()).toContain(made);
    await act(async () => {
      await firstSend(made);
    });
    // Two attempts, one row.
    expect(server.creates).toEqual([made, made]);
    expect(server.rows.filter((r) => r.sessionId === made)).toHaveLength(1);
    expect(server.runs).toEqual([made]);
    expect(localOnly()[made]).toBeUndefined();
  });

  it('a late list answer does not drop it or move the chat', async () => {
    await seed([old('a')], 'a');
    server.listDelays = [600];
    act(() => chat().actions.openChat());
    chat().actions.markLaunch('library');
    render(<ChatPanel />);
    await settle(3);
    const made = chat().activeSessionId as string;
    await settle(80);
    expect(chat().activeSessionId).toBe(made);
    expect(ids()).toContain(made);
    expect(server.creates).toEqual([]);
  });

  it('offers "Expand chat" only once the conversation is on the server', async () => {
    await seed([old('a')], 'a');
    const view = await launchLibrary({ panelOpen: true });
    const made = chat().activeSessionId as string;
    // Its address (/chat/<id>) would not open after a reload while the server has no row.
    expect(view.queryByLabelText('chat:PANEL.EXPAND')).toBeNull();
    await act(async () => {
      await firstSend(made);
    });
    expect(view.queryByLabelText('chat:PANEL.EXPAND')).not.toBeNull();
  });

  it('is left out of the sessions the launcher and Agents list until it is sent', async () => {
    await seed([old('a')], 'a');
    await launchLibrary({ panelOpen: true });
    const made = chat().activeSessionId as string;
    const { result } = renderHook(() => useChatSessions());
    expect(result.current.map((s) => s.id)).toEqual(['a']);
    await act(async () => {
      await firstSend(made);
    });
    expect(result.current.map((s) => s.id)).toContain(made);
  });

  // The three tests below reset the module registry, as a page reload does. Tests after them
  // would find fresh copies of the modules that load others at run time (`import()`), so these
  // stay last in this describe, and nothing in the file runs a send after them.
  it('press, reload, press: still no create, a fresh id each time', async () => {
    await seed([old('a')], 'a');
    const view = await launchLibrary({ panelOpen: true });
    const first = chat().activeSessionId as string;
    view.unmount();
    // A reload: the page's modules start again, the browser storage stays.
    vi.resetModules();
    const fresh = await import('../../store/chatStore');
    const { ChatPanel: FreshPanel } = await import('../ChatPanel');
    (await import('@/shared/api/activeSpace')).setActiveSpaceId('library');
    const state = () => fresh.getChatState();
    // The old draft id is not shown as active again, and nothing was asked of the server.
    expect(state().activeSessionId).not.toBe(first);
    expect(server.creates).toEqual([]);
    act(() => state().actions.markLaunch('library'));
    act(() => state().actions.openChat());
    render(<FreshPanel />);
    await settle();
    const second = state().activeSessionId as string;
    expect(second).not.toBe(first);
    expect(second).not.toBe('a');
    expect(state().messages).toEqual([]);
    expect(server.creates).toEqual([]);
  });

  it('a reload with the panel open on an untouched draft opens an empty new one, not an older chat', async () => {
    await seed([old('a'), old('b')], 'b');
    const view = await launchLibrary({ panelOpen: true });
    const first = chat().activeSessionId as string;
    view.unmount();
    vi.resetModules();
    const fresh = await import('../../store/chatStore');
    const { ChatPanel: FreshPanel } = await import('../ChatPanel');
    const state = () => fresh.getChatState();
    // No tile press this time: the page was reloaded with the panel open.
    expect(state().isOpen).toBe(true);
    render(<FreshPanel />);
    await settle();
    const now = state().activeSessionId as string;
    expect(now).not.toBe(first);
    expect(now).not.toBe('a');
    expect(now).not.toBe('b');
    expect(state().messages).toEqual([]);
    expect(server.creates).toEqual([]);
  });

  it('a reload after a sent message opens the older chat as before', async () => {
    await seed([old('a'), old('b')], 'b');
    const view = await launchLibrary({ panelOpen: true });
    const first = chat().activeSessionId as string;
    // The send's create, through this file's own copy of the store (earlier tests in this
    // describe reset the registry, so the turn controller would load another copy).
    await act(async () => {
      await chat().actions.ensureSessionOnServer(first);
    });
    view.unmount();
    vi.resetModules();
    const fresh = await import('../../store/chatStore');
    const { ChatPanel: FreshPanel } = await import('../ChatPanel');
    render(<FreshPanel />);
    await settle();
    expect(fresh.getChatState().activeSessionId).toBe(first);
  });
});

describe('what a launch leaves alone (O6)', () => {
  it('keeps the conversation it left, and its messages, in the cache', async () => {
    await seed([old('a'), old('b')], 'a');
    server.holdMessages = true;
    act(() => chat().actions.addMessage({ role: 'user', content: 'still running in a' }));
    await launchLibrary({ panelOpen: true });
    // Back to the older one: its transcript comes back from the cache at once.
    act(() => chat().actions.selectSession('a'));
    expect(chat().messages.map((m) => m.content)).toContain('still running in a');
  });
});
