/**
 * After the signed-in user or the tenant changes, nothing that was asked for under the old
 * identity is written into the chat store or its message cache, in whatever order the answers
 * arrive. Real chat store and real auth store; only the server calls are stand-ins.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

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

import { getChatState } from '../chatStore';
import { getAuthActions } from '@/features/auth/store/authStore';

const user = (id: string, tenantId: string | undefined) =>
  ({ id, email: `${id}@example.org`, tenantId, teams: [], roles: [] }) as never;
const tokens = {
  accessToken: 'a',
  idToken: 'i',
  refreshToken: 'r',
  expiresAt: Date.now() + 3_600_000,
} as never;
const signIn = (id: string, tenant: string | undefined) =>
  getAuthActions().setAuthenticated(user(id, tenant), tokens);
const refresh = (id: string, tenant: string | undefined) =>
  getAuthActions().refreshAuthenticated(user(id, tenant), tokens);
const tick = (ms = 20) => new Promise((r) => setTimeout(r, ms));
const never = () => new Promise<never>(() => {});
const later = <T = unknown>() => {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
};
const oldChat = (id = 'OLD0') => ({
  id,
  title: id,
  createdAt: 1,
  updatedAt: Date.now(),
  messageCount: 0,
});
const secret = { messages: [{ id: 'm', role: 'assistant', content: 'OLD SECRET', timestamp: 1 }] };
const texts = () => getChatState().messages.map((m) => m.content);

async function seedOldChat(id = 'OLD0') {
  api.list.mockResolvedValueOnce([oldChat(id)]);
  await getChatState().actions.loadSessions();
}

beforeEach(async () => {
  Object.values(api).forEach((f) => f.mockReset());
  api.ensure.mockResolvedValue(undefined);
  api.remove.mockResolvedValue(undefined);
  api.rename.mockResolvedValue(undefined);
  getAuthActions().reset();
  signIn('u1', 'tA');
  getChatState().actions.setSessions([]);
});

describe('a late answer for a chat of the old identity', () => {
  it('does not refill the message cache after the tenant changes', async () => {
    await seedOldChat();
    const call = later();
    api.messages.mockReturnValueOnce(call.promise);
    getChatState().actions.selectSession('OLD0');
    await tick();
    refresh('u1', 'tB');
    call.resolve(secret);
    await tick();
    api.messages.mockReturnValueOnce(never());
    getChatState().actions.selectSession('OLD0');
    expect(texts()).toEqual([]);
  });

  it('does not fill the open chat when the new tenant opens the same chat id', async () => {
    await seedOldChat();
    const call = later();
    api.messages.mockReturnValueOnce(call.promise);
    getChatState().actions.selectSession('OLD0');
    await tick();
    refresh('u1', 'tB');
    api.messages.mockReturnValueOnce(never());
    getChatState().actions.selectSession('OLD0'); // the address still names it
    call.resolve(secret);
    await tick();
    expect(texts()).toEqual([]);
  });

  it('does not fill it after the next user signs in either', async () => {
    await seedOldChat();
    const call = later();
    api.messages.mockReturnValueOnce(call.promise);
    getChatState().actions.selectSession('OLD0');
    await tick();
    getAuthActions().reset();
    signIn('u2', 'tA');
    api.messages.mockReturnValueOnce(never());
    getChatState().actions.selectSession('OLD0');
    call.resolve(secret);
    await tick();
    expect(texts()).toEqual([]);
  });

  it('still fills the chat when the identity did not change', async () => {
    await seedOldChat();
    api.messages.mockResolvedValueOnce(secret);
    getChatState().actions.selectSession('OLD0');
    await tick();
    refresh('u1', 'tA'); // a token refresh
    expect(texts()).toEqual(['OLD SECRET']);
  });

  it('does not put a deleted chat back when its delete fails after the switch', async () => {
    await seedOldChat();
    const call = later();
    api.remove.mockReturnValueOnce(call.promise);
    getChatState().actions.deleteSession('OLD0');
    await tick();
    refresh('u1', 'tB');
    call.reject(new Error('refused'));
    await tick();
    expect(getChatState().sessions).toEqual([]);
    expect(getChatState().error).toBeNull();
  });

  it('puts a deleted chat back when its delete fails with no change of identity', async () => {
    await seedOldChat();
    api.remove.mockRejectedValueOnce(new Error('refused'));
    getChatState().actions.deleteSession('OLD0');
    await tick();
    expect(getChatState().sessions.map((s) => s.id)).toEqual(['OLD0']);
  });

  it('does not write a rename error into the new tenant', async () => {
    await seedOldChat();
    const call = later();
    api.rename.mockReturnValueOnce(call.promise);
    getChatState().actions.renameSession('OLD0', 'new title');
    await tick();
    refresh('u1', 'tB');
    call.reject(new Error('refused'));
    await tick();
    expect(getChatState().error).toBeNull();
  });

  it('still marks a chat of this identity unread', async () => {
    await seedOldChat();
    getChatState().actions.markSessionUnread('OLD0');
    expect(getChatState().unreadSessionIds).toEqual(['OLD0']);
  });

  it('does not add a message with no chat after the switch', async () => {
    await seedOldChat();
    api.messages.mockResolvedValue({ messages: [] });
    getChatState().actions.selectSession('OLD0');
    await tick();
    refresh('u1', 'tB');
    getChatState().actions.addMessage({ role: 'user', content: 'typed under old tenant' } as never);
    expect(texts()).toEqual([]);
  });

  it('does not open an empty panel for a prompt started across the switch', async () => {
    const created = later<void>();
    api.ensure.mockReturnValueOnce(created.promise);
    const started = getChatState().actions.startConversation('SECRET PROMPT');
    refresh('u1', 'tB');
    created.resolve();
    expect(await started).toBe(false);
    expect(getChatState().isOpen).toBe(false);
    expect(getChatState().pendingPrompt).toBeNull();
  });

  it('opens the panel for a prompt started and finished under one identity', async () => {
    expect(await getChatState().actions.startConversation('hello')).toBe(true);
    expect(getChatState().isOpen).toBe(true);
  });
});

describe('what the reset empties, and what it leaves alone', () => {
  it('drops the cached messages of the old tenant (a refused chat id stays empty)', async () => {
    await seedOldChat();
    api.messages.mockResolvedValueOnce({
      messages: [{ id: 'm', role: 'assistant', content: 'OLD CACHED', timestamp: 1 }],
    });
    getChatState().actions.selectSession('OLD0');
    await tick();
    refresh('u1', 'tB');
    api.messages.mockRejectedValueOnce(new Error('404'));
    getChatState().actions.selectSession('OLD0');
    await tick();
    expect(texts()).toEqual([]);
  });

  it('empties the open messages, tool steps, actions and staged prompt', async () => {
    const actions = getChatState().actions;
    actions.createSession('mine');
    actions.addMessage({ role: 'user', content: 'private' } as never);
    actions.addToolStep({ toolUseId: 't1', toolName: 'x', status: 'running' } as never);
    refresh('u1', 'tB');
    const s = getChatState();
    expect(s.messages).toEqual([]);
    expect(s.toolSteps).toEqual([]);
    expect(s.activeSessionId).toBeNull();
  });

  it('empties the staged prompt', async () => {
    const created = later<void>();
    api.ensure.mockReturnValueOnce(created.promise);
    void getChatState().actions.startConversation('SECRET PROMPT');
    expect(getChatState().pendingPrompt?.text).toBe('SECRET PROMPT');
    refresh('u1', 'tB');
    expect(getChatState().pendingPrompt).toBeNull();
  });

  it('keeps the chats when a user with no tenant yet gets one', async () => {
    refresh('u1', undefined);
    await seedOldChat();
    refresh('u1', 'tA');
    expect(getChatState().sessions.map((s) => s.id)).toEqual(['OLD0']);
  });

  it('empties the list when the tenant goes from one to another', async () => {
    await seedOldChat();
    refresh('u1', 'tB');
    expect(getChatState().sessions).toEqual([]);
  });
});
