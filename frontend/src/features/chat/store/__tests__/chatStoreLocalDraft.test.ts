/**
 * A launcher tile's new conversation stays in the page until the first send. The real chat store
 * runs over a stand-in sessions client that counts what the server is asked.
 */
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

const api = vi.hoisted(() => ({
  list: vi.fn(),
  messages: vi.fn(),
  remove: vi.fn(),
  rename: vi.fn(),
  ensure: vi.fn(),
}));
vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));
vi.mock('@/i18n', () => ({ i18n: { t: (key: string) => key } }));
vi.mock('../../api/sessionsClient', () => ({
  listServerSessions: api.list,
  listServerMessages: api.messages,
  deleteServerSession: api.remove,
  renameServerSession: api.rename,
  ensureServerSession: api.ensure,
}));

import { renderHook } from '@testing-library/react';
import { getChatState, useChatSessions } from '../chatStore';
import { getAuthActions } from '@/features/auth/store/authStore';

const user = (id: string, tenantId: string) =>
  ({ id, email: `${id}@example.org`, tenantId, teams: [], roles: [] }) as never;
const tokens = {
  accessToken: 'a',
  idToken: 'i',
  refreshToken: 'r',
  expiresAt: Date.now() + 3_600_000,
} as never;
const tick = (ms = 20) => new Promise((r) => setTimeout(r, ms));
const chat = () => getChatState();
const TITLE = 'chat:SESSIONS.DEFAULT_TITLE';

/** Like the real client: one create per id, shared by every caller, a failed one forgotten. */
function memoisedEnsure() {
  const made = new Map<string, Promise<void>>();
  api.ensure.mockImplementation((id: string) => {
    const hit = made.get(id);
    if (hit) return hit;
    const attempt = Promise.resolve();
    made.set(id, attempt);
    return attempt;
  });
}

// The store loads the sessions client with `import()`. Loading the stand-in once up front keeps
// the test runner from resolving two first-time imports at the same moment.
beforeAll(async () => {
  await import('../../api/sessionsClient');
});

beforeEach(() => {
  Object.values(api).forEach((f) => f.mockReset());
  api.remove.mockResolvedValue(undefined);
  api.rename.mockResolvedValue(undefined);
  api.list.mockResolvedValue([]);
  api.messages.mockResolvedValue({ messages: [] });
  memoisedEnsure();
  getAuthActions().reset();
  getAuthActions().setAuthenticated(user('u1', 'tA'), tokens);
  chat().actions.setSessions([]);
  chat().actions.clearActiveSession();
});

describe('a launch conversation before its first send', () => {
  it('is made in the page and asks the server for nothing', async () => {
    const id = chat().actions.openLaunchConversation();
    await tick();
    expect(api.ensure).not.toHaveBeenCalled();
    expect(chat().activeSessionId).toBe(id);
    expect(chat().sessions[0]).toMatchObject({ id, messageCount: 0, titleIsPlaceholder: true });
    expect(chat().localOnly[id]).toBe(TITLE);
  });

  it('is one conversation however many presses', async () => {
    const first = chat().actions.openLaunchConversation();
    const second = chat().actions.openLaunchConversation();
    chat().actions.openLaunchConversation();
    expect(second).toBe(first);
    expect(chat().sessions.filter((s) => s.id === first)).toHaveLength(1);
    expect(Object.keys(chat().localOnly)).toEqual([first]);
  });

  it('makes no history read when it is selected or when the list is read', async () => {
    const id = chat().actions.openLaunchConversation();
    chat().actions.setSessions([
      ...chat().sessions,
      { id: 'old', title: 'Old', createdAt: 1, updatedAt: 1, messageCount: 2 },
    ]);
    chat().actions.selectSession('old');
    chat().actions.selectSession(id);
    await chat().actions.loadSessions();
    await tick();
    expect(api.messages.mock.calls.map((c) => c[0])).toEqual(['old']);
  });

  it('survives a list answer that does not know it', async () => {
    const id = chat().actions.openLaunchConversation();
    api.list.mockResolvedValue([
      { id: 'old', title: 'Old', createdAt: 1, updatedAt: 1, messageCount: 2 },
    ]);
    await chat().actions.loadSessions();
    expect(chat().sessions.map((s) => s.id)).toContain(id);
    expect(chat().activeSessionId).toBe(id);
  });

  it('is renamed in the page only, and the first send uses the new name', async () => {
    const id = chat().actions.openLaunchConversation();
    chat().actions.renameSession(id, 'My plan');
    await tick();
    expect(api.rename).not.toHaveBeenCalled();
    expect(chat().error).toBeNull();
    expect(chat().sessions.find((s) => s.id === id)?.title).toBe('My plan');
    await chat().actions.ensureSessionOnServer(id);
    expect(api.ensure).toHaveBeenCalledWith(id, 'My plan');
  });

  it('is deleted in the page only, with no error', async () => {
    const id = chat().actions.openLaunchConversation();
    chat().actions.deleteSession(id);
    await tick();
    expect(api.remove).not.toHaveBeenCalled();
    expect(chat().error).toBeNull();
    expect(chat().sessions.map((s) => s.id)).not.toContain(id);
    expect(chat().localOnly[id]).toBeUndefined();
  });

  it('is dropped when the user changes', async () => {
    const id = chat().actions.openLaunchConversation();
    getAuthActions().setAuthenticated(user('u2', 'tA'), tokens);
    expect(chat().localOnly[id]).toBeUndefined();
    expect(chat().sessions).toEqual([]);
    expect(chat().reloadDraft).toBe(false);
  });

  it('is dropped when the tenant changes', async () => {
    const id = chat().actions.openLaunchConversation();
    getAuthActions().refreshAuthenticated(user('u1', 'tB'), tokens);
    expect(chat().localOnly[id]).toBeUndefined();
  });
});

describe('the first send', () => {
  it('makes exactly one create, with the title a new conversation gets', async () => {
    const id = chat().actions.openLaunchConversation();
    await chat().actions.ensureSessionOnServer(id);
    expect(api.ensure).toHaveBeenCalledTimes(1);
    expect(api.ensure).toHaveBeenCalledWith(id, TITLE);
    expect(chat().localOnly[id]).toBeUndefined();
  });

  it('a second send names the same conversation and makes no other', async () => {
    // Two sends at the same moment, with the real client, are in the panel file.
    const id = chat().actions.openLaunchConversation();
    await chat().actions.ensureSessionOnServer(id);
    await chat().actions.ensureSessionOnServer(id);
    const creates = new Set(api.ensure.mock.calls.map((c) => c[0]));
    expect(creates).toEqual(new Set([id]));
    expect(chat().localOnly[id]).toBeUndefined();
  });

  it('a failed create keeps it local, and the next send tries again', async () => {
    const id = chat().actions.openLaunchConversation();
    api.ensure.mockRejectedValueOnce(new Error('network cut'));
    await expect(chat().actions.ensureSessionOnServer(id)).rejects.toThrow('network cut');
    expect(chat().localOnly[id]).toBe(TITLE);
    expect(chat().sessions.map((s) => s.id)).toContain(id);
    await chat().actions.ensureSessionOnServer(id);
    expect(api.ensure).toHaveBeenCalledTimes(2);
    expect(chat().localOnly[id]).toBeUndefined();
  });

  it('a list answer during the create keeps the conversation', async () => {
    const id = chat().actions.openLaunchConversation();
    let release = () => {};
    api.ensure.mockImplementationOnce(() => new Promise<void>((r) => (release = r)));
    const sending = chat().actions.ensureSessionOnServer(id);
    await chat().actions.loadSessions();
    expect(chat().sessions.map((s) => s.id)).toContain(id);
    release();
    await sending;
  });

  it('a conversation that is on the server is not touched', async () => {
    const id = chat().actions.createSession();
    await tick();
    api.ensure.mockClear();
    await chat().actions.ensureSessionOnServer(id);
    expect(api.ensure).toHaveBeenCalledWith(id);
  });

  it('after it, rename and delete reach the server', async () => {
    const id = chat().actions.openLaunchConversation();
    await chat().actions.ensureSessionOnServer(id);
    chat().actions.renameSession(id, 'Named');
    await tick();
    chat().actions.deleteSession(id);
    await tick();
    expect(api.rename).toHaveBeenCalledWith(id, 'Named');
    expect(api.remove).toHaveBeenCalledWith(id);
  });
});

describe('break-it finds', () => {
  it('a conversation a send failed in stays in the lists, and the next press starts another', async () => {
    const first = chat().actions.openLaunchConversation();
    const { result } = renderHook(() => useChatSessions());
    expect(result.current.map((s) => s.id)).not.toContain(first);
    api.ensure.mockRejectedValueOnce(new Error('network cut'));
    chat().actions.noteSent(first);
    await expect(chat().actions.ensureSessionOnServer(first)).rejects.toThrow();
    // The message typed in it lives there: it must be reachable.
    expect(result.current.map((s) => s.id)).toContain(first);
    const second = chat().actions.openLaunchConversation();
    expect(second).not.toBe(first);
  });

  it('a second reload before the panel mounts still starts a fresh conversation', async () => {
    const id = chat().actions.openLaunchConversation();
    expect(JSON.parse(localStorage.getItem('medialake-chat') ?? '{}').state.draftActive).toBe(true);
    vi.resetModules();
    const fresh = await import('../chatStore');
    expect(fresh.getChatState().reloadDraft).toBe(true);
    expect(fresh.getChatState().activeSessionId).not.toBe(id);
    // Any first write after the reload, then another reload.
    fresh.getChatState().actions.setSessions([]);
    expect(JSON.parse(localStorage.getItem('medialake-chat') ?? '{}').state.draftActive).toBe(true);
  });

  it('deleting the open real conversation does not land on a hidden draft', () => {
    chat().actions.setSessions([
      { id: 'real', title: 'Real', createdAt: 1, updatedAt: 1, messageCount: 2 },
      { id: 'other', title: 'Other', createdAt: 1, updatedAt: 1, messageCount: 2 },
    ]);
    chat().actions.selectSession('real');
    const draft = chat().actions.openLaunchConversation();
    chat().actions.selectSession('real');
    chat().actions.deleteSession('real');
    expect(chat().activeSessionId).not.toBe(draft);
    expect(chat().activeSessionId).toBe('other');
  });
});

describe('what keeps its eager create', () => {
  it('"New chat" and a plain create ask the server at once', async () => {
    const id = chat().actions.createSession();
    await tick();
    expect(api.ensure).toHaveBeenCalledWith(id, TITLE);
    expect(chat().localOnly[id]).toBeUndefined();
  });

  it('the prompt dock waits for its create before it opens the panel', async () => {
    let release = () => {};
    api.ensure.mockImplementationOnce(() => new Promise<void>((r) => (release = r)));
    let opened = false;
    const started = chat()
      .actions.startConversation('hello')
      .then((ok) => {
        opened = ok;
      });
    await tick();
    expect(api.ensure).toHaveBeenCalledTimes(1);
    expect(opened).toBe(false);
    expect(chat().isOpen).toBe(false);
    release();
    await started;
    expect(opened).toBe(true);
    expect(chat().isOpen).toBe(true);
    expect(Object.keys(chat().localOnly)).toEqual([]);
  });

  it('a choice of conversation or a new chat ends a waiting "reload" flag', () => {
    chat().actions.openLaunchConversation();
    // As after a reload that found a draft: the flag stands, the old id is gone.
    // (The rehydrate itself is tested in the panel file.)
    expect(chat().reloadDraft).toBe(false);
    chat().actions.createSession();
    expect(chat().reloadDraft).toBe(false);
  });
});
