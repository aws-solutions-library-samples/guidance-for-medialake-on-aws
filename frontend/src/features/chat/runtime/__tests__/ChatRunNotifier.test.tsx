/**
 * ChatRunNotifier — which run outcomes may raise an unread/toast.
 *
 * This is the regression net for the bug that caused repeated churn: the old
 * signal (assistant-ui `thread.runEnd`) fires on completed OR errored OR
 * CANCELLED runs, so leaving a conversation mid-run notified "the agent
 * replied" before it had. These tests drive the AG-UI protocol subscriber
 * directly and assert that ONLY a server RUN_FINISHED with outcome "success"
 * notifies, and that it flags OUR session id (not the runtime's internal
 * thread id).
 */
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render } from '@testing-library/react';
import type { AgentSubscriber } from '@ag-ui/client';

const markSessionUnread = vi.fn();
const openChat = vi.fn();
const selectSession = vi.fn();
const clearSessionUnread = vi.fn();
const updateSessionMeta = vi.fn();
const renameSession = vi.fn();
const toast = vi.fn();

vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));
vi.mock('@/i18n', () => ({ i18n: { t: (k: string) => k } }));
vi.mock('@/config/design-system', () => ({ toast: (...a: unknown[]) => toast(...a) }));

// Store: not viewing any conversation by default (so a completion notifies).
let viewState = {
  chatViewVisible: false,
  activeSessionId: null as string | null,
  sessions: [{ id: 'sess-1', title: 'Session One' }] as Array<{
    id: string;
    title: string;
    titleIsPlaceholder?: boolean;
  }>,
};
vi.mock('../../store', () => ({
  useChatActions: () => ({
    markSessionUnread,
    openChat,
    selectSession,
    clearSessionUnread,
    updateSessionMeta,
    renameSession,
  }),
  useChatViewVisible: () => viewState.chatViewVisible,
  useActiveSessionId: () => viewState.activeSessionId,
  useChatSessions: () => viewState.sessions,
}));

// Capture the assistant-ui diagnostic listener without needing a runtime.
vi.mock('@assistant-ui/react', () => ({ useAuiEvent: () => undefined }));

import { ChatRunNotifier } from '../ChatRunNotifier';
import { getAuthActions } from '@/features/auth/store/authStore';

/** A stand-in agent that records the subscriber so tests can fire events. */
function makeAgent() {
  let sub: AgentSubscriber | undefined;
  const unsubscribe = vi.fn();
  return {
    agent: {
      subscribe: (s: AgentSubscriber) => {
        sub = s;
        return { unsubscribe };
      },
    },
    fire: () => sub!,
    unsubscribe,
  };
}

// Minimal params: the handlers only read `event` / `outcome` / `error`.
const params = (extra: Record<string, unknown>) =>
  ({ messages: [], state: {}, agent: {}, input: {}, ...extra }) as never;

const finishedEvent = { threadId: 'aui-internal-thread-xyz', runId: 'run-1' };

describe('ChatRunNotifier — run outcome gating', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    viewState = {
      chatViewVisible: false,
      activeSessionId: null,
      sessions: [{ id: 'sess-1', title: 'Session One' }],
    };
  });

  const mount = () => {
    const h = makeAgent();
    render(<ChatRunNotifier sessionId="sess-1" agent={h.agent as never} />);
    return h;
  };

  it('notifies on RUN_FINISHED with outcome success', async () => {
    const h = mount();
    await h.fire().onRunFinishedEvent!(params({ event: finishedEvent, outcome: 'success' }));
    expect(markSessionUnread).toHaveBeenCalledWith('sess-1');
    expect(toast).toHaveBeenCalledTimes(1);
  });

  it('flags nothing when the tenant changed after the run began', async () => {
    const signed = (tenantId: string) =>
      ({ id: 'u1', email: 'u@example.org', tenantId, teams: [], roles: [] }) as never;
    const tokens = { accessToken: 'a', idToken: 'i', refreshToken: 'r', expiresAt: 1 } as never;
    getAuthActions().setAuthenticated(signed('tA'), tokens);
    const h = mount();
    getAuthActions().refreshAuthenticated(signed('tB'), tokens);
    await h.fire().onRunFinishedEvent!(params({ event: finishedEvent, outcome: 'success' }));
    expect(markSessionUnread).not.toHaveBeenCalled();
    expect(updateSessionMeta).not.toHaveBeenCalled();
    expect(toast).not.toHaveBeenCalled();
  });

  it('flags OUR session id, not the runtime internal thread id', async () => {
    const h = mount();
    await h.fire().onRunFinishedEvent!(params({ event: finishedEvent, outcome: 'success' }));
    expect(markSessionUnread).toHaveBeenCalledWith('sess-1');
    expect(markSessionUnread).not.toHaveBeenCalledWith('aui-internal-thread-xyz');
  });

  it('does NOT notify when the run was cancelled/aborted (onRunFailed)', async () => {
    const h = mount();
    await h.fire().onRunFailed!(params({ error: new Error('aborted') }));
    expect(markSessionUnread).not.toHaveBeenCalled();
    expect(toast).not.toHaveBeenCalled();
  });

  it('does NOT notify on a server RUN_ERROR', async () => {
    const h = mount();
    await h.fire().onRunErrorEvent!(params({ event: { message: 'boom' } }));
    expect(markSessionUnread).not.toHaveBeenCalled();
    expect(toast).not.toHaveBeenCalled();
  });

  it('does NOT notify on an interrupt outcome (run paused, not finished)', async () => {
    const h = mount();
    await h.fire().onRunFinishedEvent!(
      params({ event: finishedEvent, outcome: 'interrupt', interrupts: [] })
    );
    expect(markSessionUnread).not.toHaveBeenCalled();
    expect(toast).not.toHaveBeenCalled();
  });

  it('does NOT notify when the user is already viewing that conversation', async () => {
    viewState = {
      chatViewVisible: true,
      activeSessionId: 'sess-1',
      sessions: [{ id: 'sess-1', title: 'Session One' }],
    };
    const h = mount();
    await h.fire().onRunFinishedEvent!(params({ event: finishedEvent, outcome: 'success' }));
    expect(markSessionUnread).not.toHaveBeenCalled();
    expect(toast).not.toHaveBeenCalled();
  });

  it('still notifies when that session is active but the user is on the list view', async () => {
    viewState = {
      chatViewVisible: false,
      activeSessionId: 'sess-1',
      sessions: [{ id: 'sess-1', title: 'Session One' }],
    };
    const h = mount();
    await h.fire().onRunFinishedEvent!(params({ event: finishedEvent, outcome: 'success' }));
    expect(markSessionUnread).toHaveBeenCalledWith('sess-1');
  });

  it('unsubscribes on unmount', () => {
    const h = makeAgent();
    const { unmount } = render(<ChatRunNotifier sessionId="sess-1" agent={h.agent as never} />);
    unmount();
    expect(h.unsubscribe).toHaveBeenCalled();
  });
});

describe('ChatRunNotifier — session list metadata derivation', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    viewState = {
      chatViewVisible: false,
      activeSessionId: null,
      sessions: [{ id: 'sess-1', title: 'New Conversation', titleIsPlaceholder: true }],
    };
  });

  const mount = () => {
    const h = makeAgent();
    render(<ChatRunNotifier sessionId="sess-1" agent={h.agent as never} />);
    return h;
  };

  it('sets the preview to the latest message and the count', async () => {
    const h = mount();
    await h.fire().onRunStartedEvent!(
      params({
        event: finishedEvent,
        messages: [{ role: 'user', content: 'How many pipelines do I have?' }],
      })
    );
    expect(updateSessionMeta).toHaveBeenCalledWith('sess-1', {
      preview: 'How many pipelines do I have?',
      messageCount: 1,
    });
  });

  it('updates the preview to the agent reply when the run finishes', async () => {
    const h = mount();
    await h.fire().onRunFinishedEvent!(
      params({
        event: finishedEvent,
        outcome: 'success',
        messages: [
          { role: 'user', content: 'hi' },
          { role: 'assistant', content: 'Hello! How can I help?' },
        ],
      })
    );
    expect(updateSessionMeta).toHaveBeenCalledWith('sess-1', {
      preview: 'Hello! How can I help?',
      messageCount: 2,
    });
  });

  it('auto-titles from the first user message while still a placeholder', async () => {
    const h = mount();
    await h.fire().onRunFinishedEvent!(
      params({
        event: finishedEvent,
        outcome: 'success',
        messages: [{ role: 'user', content: 'Find sunset photos' }],
      })
    );
    expect(renameSession).toHaveBeenCalledWith('sess-1', 'Find sunset photos');
  });

  it('does NOT overwrite a title the user already set', async () => {
    viewState.sessions = [{ id: 'sess-1', title: 'My renamed chat', titleIsPlaceholder: false }];
    const h = mount();
    await h.fire().onRunFinishedEvent!(
      params({
        event: finishedEvent,
        outcome: 'success',
        messages: [{ role: 'user', content: 'anything' }],
      })
    );
    expect(renameSession).not.toHaveBeenCalled();
  });

  it('truncates a long first message into a single-line title', async () => {
    const h = mount();
    const long = 'a'.repeat(120);
    await h.fire().onRunFinishedEvent!(
      params({
        event: finishedEvent,
        outcome: 'success',
        messages: [{ role: 'user', content: long }],
      })
    );
    const title = renameSession.mock.calls[0][1] as string;
    expect(title.length).toBeLessThanOrEqual(60);
    expect(title.endsWith('…')).toBe(true);
  });

  it('strips markdown and table syntax from the preview', async () => {
    const h = mount();
    await h.fire().onRunFinishedEvent!(
      params({
        event: finishedEvent,
        outcome: 'success',
        messages: [
          { role: 'user', content: 'list pipelines' },
          {
            role: 'assistant',
            content: 'You have **10 pipelines**.\n\n| # | Name |\n|---|------|\n| 1 | Ingest |',
          },
        ],
      })
    );
    const meta = updateSessionMeta.mock.calls[0][1] as { preview: string };
    expect(meta.preview).not.toContain('**');
    expect(meta.preview).not.toContain('|');
    expect(meta.preview).toContain('You have 10 pipelines.');
  });

  it('extracts text from array-style message content parts', async () => {
    const h = mount();
    await h.fire().onRunFinishedEvent!(
      params({
        event: finishedEvent,
        outcome: 'success',
        messages: [{ role: 'user', content: [{ type: 'text', text: 'part one' }] }],
      })
    );
    expect(renameSession).toHaveBeenCalledWith('sess-1', 'part one');
  });
});
