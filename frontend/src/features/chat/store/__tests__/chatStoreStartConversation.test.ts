/**
 * startConversation — the prompt dock's entry into the chat.
 *
 * It must create a NEW session, wait until the server has it before opening the panel (the
 * panel's session, options and messages reads otherwise 404, as seen on a test deployment), hand the
 * prompt over exactly once, and keep the new session through a session-list read that
 * raced its create.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));
vi.mock('@/i18n', () => ({ i18n: { t: (key: string) => key } }));

const { ensureServerSession, listServerSessions, sessionsClient } = vi.hoisted(() => {
  const ensure = vi.fn();
  const list = vi.fn();
  return {
    ensureServerSession: ensure,
    listServerSessions: list,
    sessionsClient: () => ({
      ensureServerSession: (...a: unknown[]) => ensure(...a),
      listServerSessions: (...a: unknown[]) => list(...a),
      listServerMessages: () => Promise.resolve({ messages: [] }),
      getInterfaceAgentId: () => Promise.resolve('agent'),
    }),
  };
});
vi.mock('../../api/sessionsClient', sessionsClient);

async function freshStore() {
  vi.resetModules();
  const store = await import('../chatStore');
  const runContext = await import('../runContext');
  return { ...store, ...runContext };
}

describe('chatStore.startConversation', () => {
  beforeEach(() => {
    // The store persists `isOpen`; a previous test's open panel must not leak in.
    localStorage.clear();
    ensureServerSession.mockReset();
    listServerSessions.mockReset();
    listServerSessions.mockResolvedValue([]);
  });

  it('opens the panel on a new session only after the server has it', async () => {
    const { getChatState } = await freshStore();
    let release!: () => void;
    ensureServerSession.mockReturnValue(new Promise<void>((r) => (release = r)));
    const previous = getChatState().activeSessionId;

    const started = getChatState().actions.startConversation('  What is new?  ');
    await Promise.resolve();
    const state = getChatState();
    expect(state.activeSessionId).not.toBe(previous);
    expect(state.pendingPrompt).toEqual({ sessionId: state.activeSessionId, text: 'What is new?' });
    expect(state.isOpen).toBe(false);

    release();
    await expect(started).resolves.toBe(true);
    expect(getChatState().isOpen).toBe(true);
    expect(ensureServerSession).toHaveBeenCalledTimes(1);
    expect(ensureServerSession).toHaveBeenCalledWith(state.activeSessionId, expect.any(String));
  });

  it('hands the prompt over once, to its own session', async () => {
    const { getChatState } = await freshStore();
    ensureServerSession.mockResolvedValue(undefined);
    await getChatState().actions.startConversation('Hello');
    const id = getChatState().activeSessionId!;

    expect(getChatState().actions.takePendingPrompt('another')).toBeNull();
    expect(getChatState().actions.takePendingPrompt(id)).toBe('Hello');
    expect(getChatState().actions.takePendingPrompt(id)).toBeNull();
  });

  it("parks the dock's mentions and page-context choice for the first run", async () => {
    const { getChatState, takeRunContext } = await freshStore();
    ensureServerSession.mockResolvedValue(undefined);
    const mention = { type: 'asset', key: 'title', value: 'A', id: 'a-1', displayValue: 'A' };
    await getChatState().actions.startConversation('Hi', {
      mentions: [mention],
      omitPageContext: true,
    });
    expect(takeRunContext(getChatState().activeSessionId)).toEqual({
      mentions: [mention],
      omitPageContext: true,
    });
  });

  it('leaves the panel closed and drops the prompt when the server create fails', async () => {
    const { getChatState, takeRunContext } = await freshStore();
    ensureServerSession.mockRejectedValue(new Error('boom'));
    const mention = { type: 'asset', key: 'title', value: 'A', id: 'a-1', displayValue: 'A' };

    await expect(
      getChatState().actions.startConversation('Hi', { mentions: [mention] })
    ).resolves.toBe(false);
    expect(getChatState().isOpen).toBe(false);
    expect(getChatState().pendingPrompt).toBeNull();
    expect(takeRunContext(getChatState().activeSessionId).mentions).toEqual([]);
  });

  it('refuses an empty prompt without creating a session', async () => {
    const { getChatState } = await freshStore();
    const before = getChatState().sessions.length;
    await expect(getChatState().actions.startConversation('   ')).resolves.toBe(false);
    expect(getChatState().sessions.length).toBe(before);
    expect(ensureServerSession).not.toHaveBeenCalled();
  });

  it('keeps the pending session through a session-list read that missed it', async () => {
    const { getChatState } = await freshStore();
    ensureServerSession.mockResolvedValue(undefined);
    await getChatState().actions.startConversation('Hello');
    const id = getChatState().activeSessionId!;

    listServerSessions.mockResolvedValue([
      { id: 'older', title: 'Older', createdAt: 1, updatedAt: 1, messageCount: 2 },
    ]);
    await getChatState().actions.loadSessions();
    expect(getChatState().sessions.map((s) => s.id)).toContain(id);
    expect(getChatState().activeSessionId).toBe(id);
  });
});
