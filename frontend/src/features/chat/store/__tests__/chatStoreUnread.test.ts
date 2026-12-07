/**
 * Unread / completed-turn indicator behaviour.
 *
 * Driven through the exported hooks (the store instance is intentionally
 * private), mirroring chatStoreSupersession.test.ts.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { renderHook, act } from '@testing-library/react';

vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));
vi.mock('@/i18n', () => ({ i18n: { t: (key: string) => key } }));

import {
  useChatActions,
  useUnreadSessionIds,
  useChatSessions,
  useActiveSessionId,
} from '../chatStore';

function harness() {
  return renderHook(() => ({
    actions: useChatActions(),
    unread: useUnreadSessionIds(),
    sessions: useChatSessions(),
    activeId: useActiveSessionId(),
  }));
}

describe('chatStore — unread indicator', () => {
  beforeEach(() => {
    const { result } = harness();
    act(() => {
      // Reset any leftover unread flags from prior tests.
      result.current.unread.forEach((id) => result.current.actions.clearSessionUnread(id));
      result.current.actions.setSessions([]);
    });
  });

  it('markSessionUnread flags the session', () => {
    const { result } = harness();
    act(() => {
      result.current.actions.setSessions([
        { id: 's1', title: 'One', createdAt: 1, updatedAt: 1, messageCount: 2 },
      ]);
      result.current.actions.markSessionUnread('s1');
    });
    expect(result.current.unread).toContain('s1');
  });

  it('markSessionUnread is idempotent', () => {
    const { result } = harness();
    act(() => {
      result.current.actions.markSessionUnread('s2');
      result.current.actions.markSessionUnread('s2');
    });
    expect(result.current.unread.filter((id) => id === 's2')).toHaveLength(1);
  });

  it('clearSessionUnread removes the flag', () => {
    const { result } = harness();
    act(() => {
      result.current.actions.markSessionUnread('s3');
    });
    expect(result.current.unread).toContain('s3');
    act(() => {
      result.current.actions.clearSessionUnread('s3');
    });
    expect(result.current.unread).not.toContain('s3');
  });

  it('selecting a session clears its unread flag', () => {
    const { result } = harness();
    act(() => {
      result.current.actions.setSessions([
        { id: 's4', title: 'Four', createdAt: 1, updatedAt: 1, messageCount: 2 },
      ]);
      result.current.actions.markSessionUnread('s4');
    });
    expect(result.current.unread).toContain('s4');
    act(() => {
      result.current.actions.selectSession('s4');
    });
    expect(result.current.unread).not.toContain('s4');
  });
});
