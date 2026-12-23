/**
 * `clearActiveSession`: no session is active and nothing of it stays on screen, but the session
 * itself stays in the list. The shell calls it when the tenant changes.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../api/sessionsClient', () => ({
  ensureServerSession: vi.fn().mockResolvedValue(undefined),
  deleteServerSession: vi.fn().mockResolvedValue(undefined),
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { getChatState } from '../store/chatStore';

describe('clearActiveSession', () => {
  beforeEach(() => getChatState().actions.clearActiveSession());

  it('leaves no active session and no transcript, and keeps the session in the list', () => {
    const { actions } = getChatState();
    const id = actions.createSession('Planning');
    actions.addMessage({ role: 'user', content: 'hello' });
    expect(getChatState().activeSessionId).toBe(id);
    expect(getChatState().messages).toHaveLength(1);

    actions.clearActiveSession();

    const after = getChatState();
    expect(after.activeSessionId).toBeNull();
    expect(after.messages).toEqual([]);
    expect(after.toolSteps).toEqual([]);
    expect(after.pendingActions).toEqual([]);
    expect(after.pendingPrompt).toBeNull();
    expect(after.sessions.map((s) => s.id)).toContain(id);
  });

  it('is harmless with no active session', () => {
    expect(() => getChatState().actions.clearActiveSession()).not.toThrow();
    expect(getChatState().activeSessionId).toBeNull();
  });
});
