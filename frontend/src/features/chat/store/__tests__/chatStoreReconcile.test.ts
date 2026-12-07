/**
 * loadSessions must NOT infer unread from the session list.
 *
 * Unread flagging is driven by the live thread.runEnd event (ChatRunNotifier),
 * which fires when the AGENT finishes. The only list signal, updatedAt, also
 * bumps on the USER's own send, so inferring unread from it flagged a session
 * the instant you sent — before any reply. This test locks in that loadSessions
 * only refreshes/sorts/prunes and never adds unread ids, while preserving the
 * best-known message count (the list endpoint's message_count is stale/0).
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { renderHook, act } from '@testing-library/react';

vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));
vi.mock('@/i18n', () => ({ i18n: { t: (key: string) => key } }));

const listServerSessions = vi.fn();
const listServerMessages = vi.fn();
vi.mock('../../api/sessionsClient', () => ({
  listServerSessions: (...a: unknown[]) => listServerSessions(...a),
  listServerMessages: (...a: unknown[]) => listServerMessages(...a),
  ensureSessionRegistered: vi.fn().mockResolvedValue(undefined),
  getInterfaceAgentId: vi.fn().mockResolvedValue('agent'),
  loadAgUiHistory: vi.fn().mockResolvedValue([]),
}));

async function freshStore() {
  vi.resetModules();
  return import('../chatStore');
}

describe('chatStore.loadSessions — no list-inferred unread', () => {
  beforeEach(() => {
    listServerSessions.mockReset();
    listServerMessages.mockReset();
    listServerMessages.mockResolvedValue({ messages: [] });
  });

  it('never flags unread from the list, even when updatedAt advances', async () => {
    const { useChatActions, useUnreadSessionIds } = await freshStore();
    const { result } = renderHook(() => ({
      actions: useChatActions(),
      unread: useUnreadSessionIds(),
    }));

    const load = async (updatedAt: number) => {
      listServerSessions.mockResolvedValue([
        { id: 'x', title: 'X', createdAt: 1, updatedAt, messageCount: 0 },
      ]);
      await act(async () => {
        await result.current.actions.loadSessions();
      });
    };

    await load(1000);
    await load(5000); // updatedAt jumped (e.g. a user send) — must NOT flag.
    expect(result.current.unread).not.toContain('x');
  });

  it('prunes unread ids that no longer exist and preserves the best-known count', async () => {
    const { useChatActions, useUnreadSessionIds, useChatSessions } = await freshStore();
    const { result } = renderHook(() => ({
      actions: useChatActions(),
      unread: useUnreadSessionIds(),
      sessions: useChatSessions(),
    }));

    // Seed a session with a known count of 3 and mark it unread (as the live
    // thread.runEnd path would).
    listServerSessions.mockResolvedValue([
      { id: 'keep', title: 'Keep', createdAt: 1, updatedAt: 1000, messageCount: 3 },
    ]);
    await act(async () => {
      await result.current.actions.loadSessions();
    });
    act(() => result.current.actions.markSessionUnread('keep'));
    act(() => result.current.actions.markSessionUnread('gone'));
    expect(result.current.unread).toEqual(expect.arrayContaining(['keep', 'gone']));

    // Reload: 'gone' is absent → pruned; 'keep' stays; the list's stale 0 count
    // must not clobber the known 3.
    listServerSessions.mockResolvedValue([
      { id: 'keep', title: 'Keep', createdAt: 1, updatedAt: 2000, messageCount: 0 },
    ]);
    await act(async () => {
      await result.current.actions.loadSessions();
    });
    expect(result.current.unread).toContain('keep');
    expect(result.current.unread).not.toContain('gone');
    expect(result.current.sessions.find((s) => s.id === 'keep')?.messageCount).toBe(3);
  });
});
